"""Live collector: NewMessage / MessageEdited / MessageDeleted for allowed sources only.

Design notes
- Only events whose resolved channel id is in the allowed set are processed; all
  other chats (private chats, groups, other channels) are ignored and counted.
- Message text keeps its original Unicode in PostgreSQL; only CLI/log lines are
  plain ASCII English and never include message content.
- On edit the latest authorized version is recorded in ``message_versions`` and
  the ``messages`` row is updated. Older versions are pruned unless the user
  explicitly authorized retention via ``LIVE_KEEP_PREVIOUS_VERSIONS=1``.
- Deletion marks ``messages.deleted_at`` (no content is removed).
- History backfill state lives in ``sync_state``; live listening state lives
  separately in ``live_state``.
- After a connection loss the listener reconnects and catches up on messages
  whose id is newer than the last stored/live id (bounded by LIVE_CATCH_UP_LIMIT).
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from telethon import errors, events, utils
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.types import InputPeerSelf

from src.collectors.telegram import describe_error
from src.config import Settings
from src.database.postgres import MessageRow

MAX_LATENCY_SAMPLES = 5000


@dataclass
class LiveStats:
    started_at: datetime
    ended_at: datetime | None = None
    new_messages: int = 0
    edited_messages: int = 0
    deleted_events: int = 0
    deleted_messages_marked: int = 0
    duplicates_skipped: int = 0
    ignored_events: int = 0
    catch_up_runs: int = 0
    catch_up_recovered: int = 0
    catch_up_errors: int = 0
    reconnects: int = 0
    disconnected_events: int = 0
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


def _message_text(msg: Any) -> str | None:
    text = getattr(msg, "text", None)
    if isinstance(text, str) and text != "":
        return text
    return None


def event_channel_id(event: Any) -> int | None:
    """Resolve the positive channel id from a Telethon event's marked chat_id."""
    chat_id = getattr(event, "chat_id", None)
    if chat_id is None:
        return None
    try:
        real_id, _peer = utils.resolve_id(int(chat_id))
        return int(real_id)
    except Exception:  # noqa: BLE001
        return None


def _touch_live_state(
    db: Any,
    channel_id: int,
    *,
    message_id: int | None = None,
    event_at: datetime | None = None,
    now: datetime | None = None,
    add_events: int = 0,
    caught_up: bool = False,
    status: str = "ok",
    last_error: str | None = None,
) -> None:
    now = now or datetime.now(timezone.utc)
    state = db.get_live_state(channel_id)
    prev_last = state.last_message_id if state is not None else None
    if message_id is not None:
        last = int(message_id) if prev_last is None else max(int(prev_last), int(message_id))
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
) -> bool:
    """Store a new message (deduplicated) + version row. Returns True if inserted."""
    now = now or datetime.now(timezone.utc)
    mid = int(msg.id)
    row = MessageRow(
        channel_id=channel_id,
        message_id=mid,
        text=_message_text(msg),
        published_at=getattr(msg, "date", None),
        received_at=now,
        edited_at=getattr(msg, "edit_date", None),
    )
    inserted = db.insert_message(row)
    if not inserted:
        if stats is not None:
            stats.duplicates_skipped += 1
        _touch_live_state(db, channel_id, message_id=mid, event_at=None, now=now, add_events=0)
        db.commit()
        return False
    db.add_message_version(
        channel_id, mid, text=row.text, published_at=row.published_at,
        edited_at=row.edited_at, reason=reason, recorded_at=now,
    )
    _touch_live_state(db, channel_id, message_id=mid, event_at=now, now=now, add_events=1)
    db.commit()
    if stats is not None and reason == "new":
        stats.new_messages += 1
        pub = getattr(msg, "date", None)
        if pub is not None:
            try:
                stats.add_latency((now - pub).total_seconds())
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
) -> int:
    """Update message content, record the new authorized version and prune old ones if not allowed."""
    now = now or datetime.now(timezone.utc)
    mid = int(msg.id)
    text = _message_text(msg)
    edited_at = getattr(msg, "edit_date", None) or now
    existing = db.get_message(channel_id, mid)
    if existing is None:
        db.insert_message(
            MessageRow(
                channel_id=channel_id, message_id=mid, text=text,
                published_at=getattr(msg, "date", None), received_at=now, edited_at=edited_at,
            )
        )
    else:
        db.update_message_content(channel_id, mid, text=text, edited_at=edited_at)
    version = db.add_message_version(
        channel_id, mid, text=text, published_at=getattr(msg, "date", None),
        edited_at=edited_at, reason=reason, recorded_at=now,
    )
    if not settings.live_keep_previous_versions:
        db.prune_message_versions(channel_id, mid, keep_from_version=version)
    _touch_live_state(db, channel_id, message_id=mid, event_at=now, now=now, add_events=1)
    db.commit()
    if stats is not None:
        stats.edited_messages += 1
    return version


def process_deleted_messages(
    db: Any,
    channel_id: int,
    deleted_ids: Iterable[int],
    *,
    stats: LiveStats | None = None,
    now: datetime | None = None,
) -> int:
    """Mark messages as deleted (deleted_at). Returns how many stored rows were marked."""
    now = now or datetime.now(timezone.utc)
    ids = [int(i) for i in deleted_ids]
    if not ids:
        return 0
    marked = db.mark_messages_deleted(channel_id, ids, deleted_at=now)
    _touch_live_state(db, channel_id, message_id=None, event_at=now, now=now, add_events=len(ids))
    db.commit()
    if stats is not None:
        stats.deleted_events += 1
        stats.deleted_messages_marked += int(marked)
    return marked


async def catch_up_source(
    client: Any,
    db: Any,
    entity: Any,
    *,
    settings: Settings,
    stats: LiveStats | None = None,
    limit: int | None = None,
) -> int:
    """Fetch messages newer than the last stored/live message id for one source."""
    channel_id = int(entity.id)
    state = db.get_live_state(channel_id)
    baseline: int | None = None
    if state is not None and state.last_message_id is not None:
        baseline = state.last_message_id
    else:
        baseline = db.message_stats(channel_id)["max_message_id"]
    cap = int(limit or settings.live_catch_up_limit)
    recovered = 0
    try:
        if baseline:
            iterator = client.iter_messages(entity, min_id=baseline, reverse=True, limit=cap)
        else:
            iterator = client.iter_messages(entity, limit=cap)
        async for msg in iterator:
            if process_new_message(
                db, channel_id, msg, settings=settings, stats=stats,
                now=datetime.now(timezone.utc), reason="catch_up",
            ):
                recovered += 1
        _touch_live_state(
            db, channel_id, message_id=baseline, event_at=None,
            now=datetime.now(timezone.utc), add_events=0, caught_up=True,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return recovered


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
    """Registers Telethon event handlers and runs the listen loop with reconnect/catch-up."""

    def __init__(
        self,
        client: Any,
        db: Any,
        settings: Settings,
        entities: dict[int, Any],
        labels: dict[int, str] | None = None,
        print_fn: Any = print,
    ) -> None:
        self.client = client
        self.db = db
        self.settings = settings
        self.entities: dict[int, Any] = dict(entities)
        self.labels: dict[int, str] = labels or {cid: str(cid) for cid in self.entities}
        self.print_fn = print_fn
        self.allowed = set(self.entities)
        self.stats = LiveStats(started_at=datetime.now(timezone.utc))
        self._handlers_registered = False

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
        now = datetime.now(timezone.utc)
        msg = event.message
        try:
            inserted = process_new_message(
                self.db, channel_id, msg, settings=self.settings, stats=self.stats, now=now, reason="new",
            )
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
        now = datetime.now(timezone.utc)
        msg = event.message
        try:
            version = process_edited_message(
                self.db, channel_id, msg, settings=self.settings, stats=self.stats, now=now,
            )
            self.print_fn(f"[event] EDIT {self._label(channel_id)} msg={msg.id} version={version}")
        except Exception as exc:  # noqa: BLE001
            self._record_error(channel_id, "edit", exc)

    async def on_message_deleted(self, event: Any) -> None:
        channel_id = event_channel_id(event)
        if channel_id not in self.allowed:
            self.stats.ignored_events += 1
            return
        now = datetime.now(timezone.utc)
        ids = list(getattr(event, "deleted_ids", []) or [])
        try:
            marked = process_deleted_messages(self.db, channel_id, ids, stats=self.stats, now=now)
            self.print_fn(
                f"[event] DELETE {self._label(channel_id)} count={len(ids)} marked={marked}"
            )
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

    async def catch_up_all(self) -> int:
        total = 0
        for channel_id, entity in self.entities.items():
            label = self._label(channel_id)
            try:
                recovered = await catch_up_source(
                    self.client, self.db, entity, settings=self.settings, stats=self.stats,
                )
            except Exception as exc:  # noqa: BLE001
                self.stats.catch_up_errors += 1
                self._record_error(channel_id, "catch-up", exc)
                recovered = 0
            self.stats.catch_up_runs += 1
            total += recovered
            self.print_fn(f"[catch-up] {label}: recovered={recovered}")
        self.stats.catch_up_recovered += total
        return total

    async def run(self, duration: float) -> LiveStats:
        """Listen for ``duration`` seconds (0 or negative = until cancelled)."""
        self.register_handlers()
        await self.check_memberships()
        await self.catch_up_all()
        deadline = (time.monotonic() + duration) if duration and duration > 0 else None
        last_catch = time.monotonic()
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                break
            remaining = (deadline - time.monotonic()) if deadline is not None else 1.0
            await asyncio.sleep(max(0.05, min(1.0, remaining)))
            if not self.client.is_connected():
                self.stats.disconnected_events += 1
                self.print_fn("[live] connection lost; waiting for reconnect...")
                while deadline is None or time.monotonic() < deadline:
                    try:
                        await self.client.connect()
                    except Exception as exc:  # noqa: BLE001
                        self.stats.errors.append(f"reconnect: {describe_error(exc)}")
                        await asyncio.sleep(2.0)
                        continue
                    if self.client.is_connected():
                        break
                if self.client.is_connected():
                    self.stats.reconnects += 1
                    self.print_fn("[live] reconnected; running catch-up...")
                    await self.catch_up_all()
                    last_catch = time.monotonic()
            if self.settings.live_catch_up_interval > 0 and time.monotonic() - last_catch >= self.settings.live_catch_up_interval:
                await self.catch_up_all()
                last_catch = time.monotonic()
        self.stats.ended_at = datetime.now(timezone.utc)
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
    for source in sources:
        try:
            entity = await client.get_entity(source)
        except Exception as exc:  # noqa: BLE001
            resolve_errors.append(f"resolve {source}: {describe_error(exc)}")
            continue
        channel_id = int(entity.id)
        entities[channel_id] = entity
        username = getattr(entity, "username", None)
        labels[channel_id] = f"@{username}" if username else str(source)
    collector = LiveCollector(client, db, settings, entities, labels, print_fn=print_fn)
    collector.stats.errors.extend(resolve_errors)
    for err in resolve_errors:
        print_fn(f"[error] {err}")
    db.ensure_schema()
    return await collector.run(duration)
