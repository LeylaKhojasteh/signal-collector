"""Collect live Telegram updates and reconcile missed messages after reconnect.

The first received new-message event is preserved as an observation. Edits and
deletions are recorded separately. Reconciliation puts messages published before
a channel's monitoring start into history and post-start messages into live tables.
Telethon catch-up can deliver delayed updates; receipt does not prove originality.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from telethon import errors, events
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.types import InputPeerSelf

from src.collectors.telegram import (
    describe_error,
    event_channel_id,
    is_channel_entity,
    is_forwarded_message,
    message_text,
)
from src.config import Settings
from src.database.postgres import MessageRow
from src.extraction.dedupe import refresh_signal_duplicates
from src.extraction.pipeline import store_live_signal

MAX_LATENCY_SAMPLES = 5000
TICK_SECONDS = 0.25
MAX_RECONCILE_PAGES = 100
RECONNECT_RETRY_SECONDS = 10.0


@dataclass
class LiveStats:
    started_at: datetime
    ended_at: datetime | None = None
    # --- live delivery (events via handlers) ---
    new_messages: int = 0
    edited_messages: int = 0
    deleted_events: int = 0
    deleted_messages_marked: int = 0
    duplicates_skipped: int = 0
    ignored_events: int = 0
    forwarded_skipped: int = 0
    # --- history reconciliation ---
    reconcile_runs: int = 0
    reconcile_new: int = 0
    reconcile_live_new: int = 0
    reconcile_edits: int = 0
    reconcile_duplicates: int = 0
    reconcile_errors: int = 0
    reconcile_truncated: int = 0
    reconcile_phase_recovered: dict[str, int] = field(default_factory=dict)
    missed_recovered: int = 0
    missed_deleted: int = 0
    routed_history: int = 0
    interrupted: bool = False
    # --- connection / native catch_up ---
    native_catch_up_calls: int = 0
    reconnects: int = 0
    disconnected_events: int = 0
    # --- API requests ---
    api_requests_total: int = 0
    api_requests_reconcile: int = 0
    api_requests_by_type: dict[str, int] = field(default_factory=dict)
    # --- misc ---
    errors: list[str] = field(default_factory=list)
    latencies: list[float] = field(default_factory=list)
    membership: dict[str, str] = field(default_factory=dict)

    def add_latency(self, seconds: float) -> None:
        if len(self.latencies) < MAX_LATENCY_SAMPLES:
            self.latencies.append(max(0.0, seconds))

    def latency_summary(self) -> dict[str, float | int | None]:
        if not self.latencies:
            return {"count": 0, "min_s": None, "avg_s": None, "max_s": None}
        vals = self.latencies
        return {
            "count": len(vals),
            "min_s": round(min(vals), 3),
            "avg_s": round(sum(vals) / len(vals), 3),
            "max_s": round(max(vals), 3),
        }


class ApiRequestCounter:
    """Counts outgoing API requests (Telethon ``client._call``) by request type."""

    def __init__(self) -> None:
        self.count = 0
        self.by_type: dict[str, int] = {}
        self.installed = False

    def install(self, client: Any) -> None:
        if self.installed:
            return
        original = getattr(client, "_call", None)
        if original is None:
            return
        counter = self

        async def counted(sender: Any, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None) -> Any:
            name = type(request).__name__
            counter.count += 1
            counter.by_type[name] = counter.by_type.get(name, 0) + 1
            return await original(sender, request, ordered=ordered, flood_sleep_threshold=flood_sleep_threshold)

        try:
            client._call = counted
            self.installed = True
        except Exception:  # noqa: BLE001 - counting is best effort
            pass


def _message_text(msg: Any) -> str | None:
    return message_text(msg)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _live_started_at(db: Any, channel_id: int) -> datetime | None:
    getter = getattr(db, "get_live_state", None)
    if getter is None:
        return None
    state = getter(channel_id)
    return getattr(state, "live_started_at", None) if state is not None else None


UPDATE_IDLE_STABLE_SECONDS = 0.25
UPDATE_POLL_SECONDS = 0.05


def _updates_idle(client: Any) -> bool:
    """Best-effort check that Telethon's update loop has nothing left to do."""
    queue = getattr(client, "_updates_queue", None)
    box = getattr(client, "_message_box", None)
    if queue is None or box is None:
        return True
    try:
        if not queue.empty():
            return False
    except Exception:  # noqa: BLE001
        return True
    if getattr(box, "getting_diff_for", None):
        return False
    pending = getattr(client, "_event_handler_tasks", None)
    if pending:
        return False
    return True


async def _wait_for_updates_idle(client: Any, timeout: float) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.1, float(timeout))
    stable_since: float | None = None
    while loop.time() < deadline:
        if _updates_idle(client):
            if stable_since is None:
                stable_since = loop.time()
            if loop.time() - stable_since >= UPDATE_IDLE_STABLE_SECONDS:
                return True
        else:
            stable_since = None
        await asyncio.sleep(UPDATE_POLL_SECONDS)
    return False


def _touch_live_state(
    db: Any,
    channel_id: int,
    *,
    checkpoint_id: int | None = None,
    event_at: datetime | None = None,
    now: datetime | None = None,
    add_events: int = 0,
    caught_up: bool = False,
    status: str = "ok",
    last_error: str | None = None,
) -> None:
    """Update recovery_state. ``checkpoint_id`` moves the recovery checkpoint (reconcile only)."""
    now = now or _utcnow()
    state = db.get_live_state(channel_id)
    prev_last = state.last_message_id if state is not None else None
    if checkpoint_id is not None:
        last = int(checkpoint_id) if prev_last is None else max(int(prev_last), int(checkpoint_id))
    else:
        last = prev_last
    prev_event = state.last_event_at if state is not None else None
    if event_at is not None and (prev_event is None or event_at > prev_event):
        last_event = event_at
    else:
        last_event = prev_event
    caught = now if caught_up else (state.caught_up_at if state is not None else None)
    events_total = (state.events_total if state is not None else 0) + int(add_events)
    db.upsert_live_state(
        channel_id,
        last_message_id=last,
        last_event_at=last_event,
        caught_up_at=caught,
        events_total=events_total,
        status=status,
        last_error=last_error,
        live_started_at=state.live_started_at if state is not None else None,
    )


def _mark_live_error(db: Any, channel_id: int, error: str) -> None:
    try:
        state = db.get_live_state(channel_id)
        db.upsert_live_state(
            channel_id,
            last_message_id=state.last_message_id if state else None,
            last_event_at=state.last_event_at if state else None,
            caught_up_at=state.caught_up_at if state else None,
            events_total=state.events_total if state else 0,
            status="error",
            last_error=error,
            live_started_at=state.live_started_at if state else None,
        )
        db.commit()
    except Exception:  # noqa: BLE001 - best effort
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


def process_new_message(
    db: Any,
    channel_id: int,
    msg: Any,
    *,
    settings: Settings,
    stats: LiveStats | None = None,
    now: datetime | None = None,
    reason: str = "new",
    advance_checkpoint: bool = False,
) -> bool:
    """Preserve the first observed new-message event; return whether inserted."""
    now = now or _utcnow()
    mid = int(msg.id)
    forwarded = is_forwarded_message(msg)
    published = getattr(msg, "date", None)
    row = MessageRow(
        channel_id=channel_id,
        message_id=mid,
        text=_message_text(msg),
        published_at=published,
        received_at=now,
        edited_at=getattr(msg, "edit_date", None),
        is_forwarded=forwarded,
        origin="live_event",
    )
    live_started_at = _live_started_at(db, channel_id)
    if published is not None and live_started_at is not None and published < live_started_at:
        # Replayed/late old message belongs to HISTORY, never to LIVE signals.
        existing_live = db.get_live_message(channel_id, mid)
        if existing_live is not None:
            if (existing_live.get("text") != row.text
                    or existing_live.get("edited_at") != row.edited_at
                    or existing_live.get("published_at") != row.published_at):
                db.record_history_difference(
                    channel_id, mid, live_text=existing_live.get("text"),
                    history_text=row.text, observed_at=now,
                    live_published_at=existing_live.get("published_at"),
                    history_published_at=row.published_at,
                    live_edited_at=existing_live.get("edited_at"),
                    history_edited_at=row.edited_at,
                )
        else:
            db.insert_history_messages([row], origin="late_event")
        if stats is not None:
            stats.routed_history += 1
        checkpoint = mid if advance_checkpoint else None
        _touch_live_state(db, channel_id, checkpoint_id=checkpoint, event_at=None, now=now)
        db.commit()
        return False
    checkpoint = mid if advance_checkpoint else None
    inserted = db.insert_live_message(row)
    if not inserted:
        if stats is not None:
            stats.duplicates_skipped += 1
        _touch_live_state(db, channel_id, checkpoint_id=checkpoint, event_at=None, now=now, add_events=0)
        db.commit()
        return False
    historical = db.get_history_message(channel_id, mid)
    if historical is not None and (historical.get("text") != row.text
            or historical.get("edited_at") != row.edited_at
            or historical.get("published_at") != row.published_at):
        db.record_history_difference(channel_id, mid, live_text=row.text,
                                     history_text=historical.get("text"), observed_at=now,
                                     live_published_at=row.published_at,
                                     history_published_at=historical.get("published_at"),
                                     live_edited_at=row.edited_at,
                                     history_edited_at=historical.get("edited_at"))
    if not forwarded:
        store_live_signal(db, channel_id, mid, row.text, row.published_at, available_at=now)
    _touch_live_state(db, channel_id, checkpoint_id=checkpoint, event_at=now, now=now, add_events=1)
    db.commit()
    if stats is not None:
        if forwarded:
            stats.forwarded_skipped += 1
        elif reason == "new":
            stats.new_messages += 1
            if published is not None:
                try:
                    stats.add_latency((now - published).total_seconds())
                except TypeError:
                    pass
    return True


def process_edited_message(
    db: Any,
    channel_id: int,
    msg: Any,
    *,
    settings: Settings,
    stats: LiveStats | None = None,
    now: datetime | None = None,
    reason: str = "edit",
    advance_checkpoint: bool = False,
) -> None:
    """Record a live edit without changing the first live observation."""
    now = now or _utcnow()
    mid = int(msg.id)
    if is_forwarded_message(msg):
        if stats is not None:
            stats.forwarded_skipped += 1
        return
    text = _message_text(msg)
    edited_at = getattr(msg, "edit_date", None) or now
    checkpoint = mid if advance_checkpoint else None
    existing = db.get_live_message(channel_id, mid)
    live_started_at = _live_started_at(db, channel_id)
    published = getattr(msg, "date", None)
    if existing is None and live_started_at is not None and published is not None and published < live_started_at:
        # An old historical message was edited. Update only the history snapshot;
        # never create a fresh live observation or live signal.
        updater = getattr(db, "update_history_message", None)
        updated = False
        if updater is not None:
            updated = bool(updater(channel_id, mid, text=text, edited_at=edited_at))
        if not updated:
            db.insert_history_messages([MessageRow(
                channel_id=channel_id, message_id=mid, text=text,
                published_at=published_at, received_at=now, edited_at=edited_at,
                origin="live_edit_old",
            )], origin="live_edit_old")
        if stats is not None:
            stats.routed_history += 1
        if advance_checkpoint:
            _touch_live_state(db, channel_id, checkpoint_id=checkpoint, event_at=None, now=now)
            db.commit()
        return
    db.add_live_event(channel_id, mid, kind="edit", text=text,
                      published_at=published, edited_at=edited_at, recorded_at=now)
    if existing is not None:
        # Only parse edits for messages already observed live; this prevents
        # out-of-order edits from creating orphan live signals.
        store_live_signal(db, channel_id, mid, text, published, available_at=now)
    _touch_live_state(db, channel_id, checkpoint_id=checkpoint, event_at=now, now=now, add_events=1)
    db.commit()
    if stats is not None:
        stats.edited_messages += 1


def process_deleted_messages(
    db: Any,
    channel_id: int,
    deleted_ids: Iterable[int],
    *,
    stats: LiveStats | None = None,
    now: datetime | None = None,
) -> int:
    """Mark messages as deleted (deleted_at). Returns how many stored rows were marked."""
    now = now or _utcnow()
    ids = [int(i) for i in deleted_ids]
    if not ids:
        return 0
    marked = db.mark_live_deleted(channel_id, ids, deleted_at=now)
    refresh_signal_duplicates(db, kind="live")
    for mid in ids:
        db.add_live_event(channel_id, mid, kind="delete", text=None,
                          published_at=None, edited_at=None, recorded_at=now)
    _touch_live_state(db, channel_id, checkpoint_id=None, event_at=now, now=now, add_events=len(ids))
    db.commit()
    if stats is not None:
        stats.deleted_events += 1
        stats.deleted_messages_marked += int(marked)
    return marked


async def reconcile_source(
    client: Any,
    db: Any,
    entity: Any,
    *,
    settings: Settings,
    stats: LiveStats | None = None,
    limit: int | None = None,
    session_window: tuple[datetime, datetime] | None = None,
) -> dict[str, Any]:
    """Store history observations separately and record text differences.

    Checkpoints move only after each stored observation commits. History cannot
    recover deletions or guarantee the original version of a message.
    """
    channel_id = int(entity.id)
    state = db.get_live_state(channel_id)
    if state is not None and state.last_message_id is not None:
        baseline: int | None = state.last_message_id
    else:
        baseline = None
    live_started_at = state.live_started_at if state is not None else None
    cap = int(limit or settings.live_catch_up_limit)
    counts: dict[str, Any] = {
        "new": 0, "live_new": 0, "edits": 0, "skipped": 0, "forwarded": 0, "deleted": 0,
        "processed": 0, "pages": 0, "last_id": baseline, "truncated": False,
    }
    seen_ids: set[int] = set()
    current = baseline
    try:
        if baseline is None:
            # Nothing stored yet: seed with the newest messages (newest first, then checkpoint).
            scanned: list[Any] = [m async for m in client.iter_messages(entity, limit=cap)]
            scanned.sort(key=lambda m: int(m.id))
            pages_iter: list[list[Any]] = [scanned] if scanned else []
            if len(scanned) >= cap:
                counts["truncated"] = True
        else:
            pages_iter = None  # type: ignore[assignment]

        async def handle_message(msg: Any, now: datetime) -> None:
            nonlocal current
            mid = int(msg.id)
            seen_ids.add(mid)
            forwarded = is_forwarded_message(msg)
            if forwarded:
                counts["forwarded"] += 1
                if stats is not None:
                    stats.forwarded_skipped += 1
            published = getattr(msg, "date", None)
            existing = db.get_live_message(channel_id, mid)
            row = MessageRow(
                channel_id=channel_id, message_id=mid, text=_message_text(msg),
                published_at=published, received_at=now,
                edited_at=getattr(msg, "edit_date", None),
                is_forwarded=forwarded, origin="reconcile",
            )
            if live_started_at is not None and published is not None and published >= live_started_at:
                # Published while monitoring: recovered messages belong to the live dataset.
                if existing is None:
                    db.insert_live_message(row)
                    if not forwarded:
                        store_live_signal(db, channel_id, mid, row.text, published, available_at=now)
                    counts["live_new"] += 1
                    if (session_window is not None and stats is not None
                            and session_window[0] <= published <= session_window[1]):
                        stats.missed_recovered += 1
                elif (existing.get("text") != row.text
                        or existing.get("edited_at") != row.edited_at
                        or existing.get("published_at") != row.published_at):
                    db.add_live_event(channel_id, mid, kind="edit", text=row.text,
                                      published_at=row.published_at,
                                      edited_at=row.edited_at or now, recorded_at=now)
                    if not forwarded:
                        store_live_signal(db, channel_id, mid, row.text, row.published_at, available_at=now)
                    counts["edits"] += 1
                else:
                    counts["skipped"] += 1
            else:
                inserted = db.insert_history_messages([row], origin="reconciliation")
                if existing is not None and (existing.get("text") != row.text
                        or existing.get("edited_at") != row.edited_at
                        or existing.get("published_at") != row.published_at):
                    db.record_history_difference(channel_id, mid, live_text=existing.get("text"),
                                                 history_text=row.text, observed_at=now,
                                                 live_published_at=existing.get("published_at"),
                                                 history_published_at=row.published_at,
                                                 live_edited_at=existing.get("edited_at"),
                                                 history_edited_at=row.edited_at)
                    counts["edits"] += 1
                elif inserted and existing is None:
                    counts["new"] += 1
                else:
                    counts["skipped"] += 1
            _touch_live_state(db, channel_id, checkpoint_id=mid, event_at=None, now=now)
            db.commit()
            counts["last_id"] = mid if counts["last_id"] is None else max(int(counts["last_id"]), mid)
            counts["processed"] += 1
            if current is None or mid > current:
                current = mid

        if pages_iter is not None:
            counts["pages"] = 1 if pages_iter else 0
            for page in pages_iter:
                for msg in page:
                    await handle_message(msg, _utcnow())
        else:
            while True:
                if counts["pages"] >= MAX_RECONCILE_PAGES:
                    counts["truncated"] = True
                    break
                counts["pages"] += 1
                got = 0
                async for msg in client.iter_messages(
                    entity, min_id=current if current else None, reverse=True, limit=cap
                ):
                    got += 1
                    await handle_message(msg, _utcnow())
                if got < cap:
                    break
        if baseline is not None and not counts["truncated"] and counts["last_id"] is not None:
            # Anything stored live inside the scanned range that Telegram no longer returns
            # was deleted while we were disconnected.
            missing = [
                mid for mid in db.list_live_message_ids(
                    channel_id, after_id=int(baseline), upto_id=int(counts["last_id"]))
                if mid not in seen_ids
            ]
            if missing:
                now = _utcnow()
                db.mark_live_deleted(channel_id, missing, deleted_at=now)
                for mid in missing:
                    db.add_live_event(channel_id, mid, kind="delete", text=None,
                                      published_at=None, edited_at=None, recorded_at=now)
                counts["deleted"] = len(missing)
        if counts["truncated"]:
            _touch_live_state(
                db, channel_id, checkpoint_id=counts["last_id"], event_at=None,
                now=_utcnow(), add_events=0, caught_up=False, status="truncated",
                last_error="reconciliation_truncated",
            )
        else:
            _touch_live_state(
                db, channel_id, checkpoint_id=counts["last_id"], event_at=None,
                now=_utcnow(), add_events=0, caught_up=True, status="ok", last_error=None,
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return counts


async def check_membership(client: Any, entity: Any) -> bool | None:
    """True if the account is a member of the channel, False if not, None if unknown."""
    try:
        await client(GetParticipantRequest(channel=entity, participant=InputPeerSelf()))
        return True
    except errors.UserNotParticipantError:
        return False
    except Exception:  # noqa: BLE001 - e.g. not a channel or API refused
        return None


class LiveCollector:
    """Registers handlers, enables native update recovery and reconciles history."""

    def __init__(
        self,
        client: Any,
        db: Any,
        settings: Settings,
        entities: dict[int, Any],
        labels: dict[int, str] | None = None,
        print_fn: Any = print,
        api_counter: ApiRequestCounter | None = None,
    ) -> None:
        self.client = client
        self.db = db
        self.settings = settings
        self.entities: dict[int, Any] = dict(entities)
        self.labels: dict[int, str] = labels or {cid: str(cid) for cid in self.entities}
        self.print_fn = print_fn
        self.allowed = set(self.entities)
        self.stats = LiveStats(started_at=_utcnow())
        self.api = api_counter or ApiRequestCounter()
        self.api.install(client)
        self._handlers_registered = False
        self._reconnected = asyncio.Event()
        self._install_reconnect_hook()

    def _install_reconnect_hook(self) -> None:
        """Observe Telethon's native auto-reconnect callback (read-only wrapping)."""
        sender = getattr(self.client, "_sender", None)
        if sender is None:
            return
        original = getattr(sender, "_auto_reconnect_callback", None)

        async def wrapped() -> None:
            try:
                if original is not None:
                    await original()
            except Exception as exc:  # noqa: BLE001
                self.stats.errors.append(f"native reconnect callback: {describe_error(exc)}")
            self._reconnected.set()

        try:
            sender._auto_reconnect_callback = wrapped
        except Exception:  # noqa: BLE001 - best effort
            pass

    def _label(self, channel_id: int) -> str:
        return self.labels.get(channel_id, f"channel:{channel_id}")

    def _record_error(self, channel_id: int | None, kind: str, exc: BaseException) -> None:
        try:
            self.db.rollback()
        except Exception:  # noqa: BLE001
            pass
        msg = describe_error(exc)
        label = self._label(channel_id) if channel_id is not None else "-"
        self.stats.errors.append(f"{kind} {label}: {msg}")
        if channel_id is not None:
            _mark_live_error(self.db, channel_id, f"{kind}: {msg}")
        self.print_fn(f"[error] {kind} {label}: {msg}")

    async def on_new_message(self, event: Any) -> None:
        channel_id = event_channel_id(event)
        if channel_id not in self.allowed:
            self.stats.ignored_events += 1
            return
        now = _utcnow()
        msg = event.message
        try:
            inserted = process_new_message(
                self.db, channel_id, msg, settings=self.settings, stats=self.stats, now=now,
                reason="new", advance_checkpoint=False,
            )
            if inserted and is_forwarded_message(msg):
                self.print_fn(f"[event] FORWARD {self._label(channel_id)} msg={msg.id} stored raw")
                return
            if inserted:
                pub = getattr(msg, "date", None)
                latency = f"{(now - pub).total_seconds():.2f}s" if pub is not None else "-"
                self.print_fn(f"[event] NEW {self._label(channel_id)} msg={msg.id} latency={latency}")
            else:
                self.print_fn(f"[event] DUPLICATE {self._label(channel_id)} msg={msg.id} skipped")
        except Exception as exc:  # noqa: BLE001
            self._record_error(channel_id, "new", exc)

    async def on_message_edited(self, event: Any) -> None:
        channel_id = event_channel_id(event)
        if channel_id not in self.allowed:
            self.stats.ignored_events += 1
            return
        now = _utcnow()
        msg = event.message
        if is_forwarded_message(msg):
            self.stats.forwarded_skipped += 1
            self.print_fn(f"[event] FORWARD EDIT {self._label(channel_id)} msg={msg.id} skipped")
            return
        try:
            process_edited_message(
                self.db, channel_id, msg, settings=self.settings, stats=self.stats, now=now,
                reason="edit", advance_checkpoint=False,
            )
            self.print_fn(f"[event] EDIT {self._label(channel_id)} msg={msg.id} recorded")
        except Exception as exc:  # noqa: BLE001
            self._record_error(channel_id, "edit", exc)

    async def on_message_deleted(self, event: Any) -> None:
        channel_id = event_channel_id(event)
        if channel_id not in self.allowed:
            self.stats.ignored_events += 1
            return
        now = _utcnow()
        ids = list(getattr(event, "deleted_ids", []) or [])
        try:
            marked = process_deleted_messages(self.db, channel_id, ids, stats=self.stats, now=now)
            self.print_fn(f"[event] DELETE {self._label(channel_id)} count={len(ids)} marked={marked}")
        except Exception as exc:  # noqa: BLE001
            self._record_error(channel_id, "delete", exc)

    def register_handlers(self) -> None:
        if self._handlers_registered:
            return
        self.client.add_event_handler(self.on_new_message, events.NewMessage())
        self.client.add_event_handler(self.on_message_edited, events.MessageEdited())
        self.client.add_event_handler(self.on_message_deleted, events.MessageDeleted())
        self._handlers_registered = True

    async def check_memberships(self) -> None:
        for channel_id, entity in self.entities.items():
            label = self._label(channel_id)
            member = await check_membership(self.client, entity)
            status = "member" if member else ("not-member" if member is False else "unknown")
            self.stats.membership[label] = status
            self.print_fn(f"[member] {label}: {status}")

    async def native_catch_up(self) -> None:
        """Ask Telethon to fetch missed updates and wait for dispatch to finish.

        Telethon 1.46 ``catch_up()`` only enqueues UpdatesTooLong; the update loop
        fetches the difference and runs handlers asynchronously afterwards.
        """
        catch_up_fn = getattr(self.client, "catch_up", None)
        if catch_up_fn is None:
            return
        try:
            await catch_up_fn()
            self.stats.native_catch_up_calls += 1
            if (getattr(self.client, "_updates_queue", None) is not None
                    and getattr(self.client, "_message_box", None) is not None):
                timeout = float(getattr(self.settings, "live_catch_up_wait_seconds", 15.0))
                idle = await _wait_for_updates_idle(self.client, timeout)
                if not idle:
                    self.stats.errors.append("native catch_up: timed out waiting for updates")
                err = getattr(self.client, "_updates_error", None)
                if err is not None:
                    self.stats.errors.append(f"native catch_up: {describe_error(err)}")
        except Exception as exc:  # noqa: BLE001
            self.stats.errors.append(f"native catch_up: {describe_error(exc)}")

    async def reconcile_all(self, phase: str) -> int:
        window = (self.stats.started_at, self.stats.ended_at or _utcnow())
        total_new = 0
        for channel_id, entity in self.entities.items():
            label = self._label(channel_id)
            before = self.api.count
            counts: dict[str, Any] | None = None
            try:
                counts = await reconcile_source(
                    self.client, self.db, entity, settings=self.settings,
                    stats=self.stats, session_window=window,
                )
            except Exception as exc:  # noqa: BLE001
                self.stats.reconcile_errors += 1
                self._record_error(channel_id, f"reconcile({phase})", exc)
            finally:
                self.stats.api_requests_reconcile += max(0, self.api.count - before)
            self.stats.reconcile_runs += 1
            if counts is not None:
                self.stats.reconcile_new += counts["new"]
                self.stats.reconcile_live_new += counts["live_new"]
                self.stats.reconcile_edits += counts["edits"]
                self.stats.reconcile_duplicates += counts["skipped"]
                self.stats.missed_deleted += counts["deleted"]
                if counts["truncated"]:
                    self.stats.reconcile_truncated += 1
                    self.stats.errors.append(
                        f"reconcile({phase}) {label}: truncated; checkpoint is not complete"
                    )
                self.stats.reconcile_phase_recovered[phase] = (
                    self.stats.reconcile_phase_recovered.get(phase, 0) + counts["new"]
                )
                total_new += counts["new"]
                self.print_fn(
                    f"[reconcile:{phase}] {label}: new={counts['new']}"
                    f" live_new={counts['live_new']} edits={counts['edits']}"
                    f" skipped={counts['skipped']} deleted={counts['deleted']} pages={counts['pages']}"
                    f" last_id={counts['last_id']} truncated={counts['truncated']}"
                    f" api={max(0, self.api.count - before)}"
                )
        return total_new

    async def run(self, duration: float) -> LiveStats:
        """Listen for ``duration`` seconds (0 or negative = until cancelled)."""
        # Handlers MUST be registered before catch_up() so recovered updates dispatch to them.
        self.register_handlers()
        for channel_id in self.entities:
            self.db.ensure_live_started(channel_id, self.stats.started_at)
        try:
            await self.check_memberships()
            await self.native_catch_up()
            await self.reconcile_all("startup")

            deadline = (time.monotonic() + duration) if duration and duration > 0 else None
            last_periodic = time.monotonic()
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                remaining = (deadline - time.monotonic()) if deadline is not None else TICK_SECONDS
                wait = max(0.05, min(TICK_SECONDS, remaining if remaining is not None else TICK_SECONDS))
                try:
                    await asyncio.wait_for(self._reconnected.wait(), timeout=wait)
                except asyncio.TimeoutError:
                    pass
                else:
                    self._reconnected.clear()
                    self.stats.reconnects += 1
                    self.print_fn("[live] native reconnect finished; native catch_up + reconcile...")
                    await self.native_catch_up()
                    await self.reconcile_all("reconnect")
                    last_periodic = time.monotonic()

                if not self.client.is_connected():
                    self.stats.disconnected_events += 1
                    self.print_fn("[live] connection not active; trying to reconnect...")
                    reconnected = False
                    next_attempt = time.monotonic()
                    while deadline is None or time.monotonic() < deadline:
                        if self.client.is_connected():
                            reconnected = True
                            break
                        if time.monotonic() >= next_attempt:
                            delay = RECONNECT_RETRY_SECONDS
                            try:
                                await self.client.connect()
                            except Exception as exc:  # noqa: BLE001 - retry until deadline
                                self.stats.errors.append(f"reconnect: {describe_error(exc)}")
                                self.print_fn(f"[error] reconnect failed: {describe_error(exc)}")
                                if isinstance(exc, errors.FloodWaitError):
                                    delay = max(delay, float(getattr(exc, "seconds", 0) or 0))
                            next_attempt = time.monotonic() + delay
                            if self.client.is_connected():
                                reconnected = True
                                break
                        wait_for = min(1.0, max(0.05, next_attempt - time.monotonic()))
                        try:
                            await asyncio.wait_for(self._reconnected.wait(), timeout=wait_for)
                        except asyncio.TimeoutError:
                            pass
                        else:
                            self._reconnected.clear()
                            if self.client.is_connected():
                                reconnected = True
                                break
                    if reconnected:
                        self.stats.reconnects += 1
                        self.print_fn("[live] connection restored; native catch_up + reconcile...")
                        await self.native_catch_up()
                        await self.reconcile_all("reconnect")
                        last_periodic = time.monotonic()

                interval = self.settings.live_catch_up_interval
                if interval > 0 and (time.monotonic() - last_periodic) >= interval:
                    self.print_fn("[live] periodic reconcile...")
                    await self.reconcile_all("periodic")
                    last_periodic = time.monotonic()
        except asyncio.CancelledError:
            self.stats.interrupted = True
            self.print_fn("[live] shutdown requested; final catch_up + reconcile...")
        finally:
            # Graceful shutdown: drain native updates and reconcile from the last
            # committed checkpoint. Per-event commits already preserved progress.
            self.stats.ended_at = _utcnow()
            try:
                await self.native_catch_up()
                await self.reconcile_all("final")
            except asyncio.CancelledError:
                self.stats.interrupted = True
            except Exception as exc:  # noqa: BLE001
                self.stats.errors.append(f"final shutdown: {describe_error(exc)}")
            self.stats.ended_at = _utcnow()
            self.stats.api_requests_total = self.api.count
            self.stats.api_requests_by_type = dict(self.api.by_type)
        return self.stats


async def run_live_listen(
    client: Any,
    db: Any,
    sources: Iterable[str | int],
    *,
    settings: Settings,
    duration: float,
    print_fn: Any = print,
) -> LiveStats:
    """Resolve allowed sources and listen for live events for ``duration`` seconds."""
    entities: dict[int, Any] = {}
    labels: dict[int, str] = {}
    resolve_errors: list[str] = []
    db.ensure_schema()
    for source in sources:
        try:
            entity = await client.get_entity(source)
        except Exception as exc:  # noqa: BLE001
            resolve_errors.append(f"resolve {source}: {describe_error(exc)}")
            continue
        if not is_channel_entity(entity):
            resolve_errors.append(f"resolve {source}: not a channel")
            continue
        channel_id = int(entity.id)
        entities[channel_id] = entity
        username = getattr(entity, "username", None)
        labels[channel_id] = f"@{username}" if username else str(source)
        db.upsert_source(channel_id, username=username, title=getattr(entity, "title", None))
        db.commit()
    collector = LiveCollector(client, db, settings, entities, labels, print_fn=print_fn)
    collector.stats.errors.extend(resolve_errors)
    for err in resolve_errors:
        print_fn(f"[error] {err}")
    stats = await collector.run(duration)
    stats.api_requests_total = collector.api.count
    stats.api_requests_by_type = dict(collector.api.by_type)
    return stats
