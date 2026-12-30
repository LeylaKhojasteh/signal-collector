"""Historical backfill collector: reads messages newest->older and stores them via Database.

Resume support: progress is committed every batch together with
``history_sync_state`` (``oldest_collected_id`` = lowest message id stored so
far). The next run starts with ``offset_id=<oldest_collected_id>`` so it
continues where the previous run stopped after a disconnect/interruption.
Duplicate rows are skipped by the unique (channel_id, message_id) constraint.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from src.collectors.telegram import describe_error, is_forwarded_message
from src.config import Settings
from src.database.postgres import MessageRow


@dataclass
class CollectResult:
    source: str
    channel_id: int | None = None
    title: str | None = None
    fetched: int = 0
    inserted: int = 0
    skipped_existing: int = 0
    skipped_forwarded: int = 0
    skipped_live: int = 0
    resumed_from_id: int | None = None
    oldest_stored_id: int | None = None
    newest_stored_id: int | None = None
    total_in_db: int = 0
    duration_s: float = 0.0
    status: str = "ok"
    error: str | None = None


def _message_text(msg: Any) -> str | None:
    text = getattr(msg, "text", None)
    if isinstance(text, str) and text != "":
        return text
    return None


async def collect_history(
    client: Any,
    db: Any,
    source: str | int,
    *,
    limit: int,
    settings: Settings,
    received_at: datetime | None = None,
) -> CollectResult:
    """Fetch up to ``limit`` messages for one source and persist them batch by batch."""
    started = time.perf_counter()
    received = received_at or datetime.now(timezone.utc)
    result = CollectResult(source=str(source))
    channel_id: int | None = None
    oldest: int | None = None
    newest: int | None = None
    stored_oldest: int | None = None
    stored_newest: int | None = None
    total = 0
    batch: list[MessageRow] = []
    try:
        entity = await client.get_entity(source)
        channel_id = int(entity.id)
        result.channel_id = channel_id
        result.title = getattr(entity, "title", None)
        username = getattr(entity, "username", None)
        if not username and isinstance(source, str):
            username = source.lstrip("@") or None
        db.upsert_source(channel_id, username=username, title=result.title)
        db.commit()

        live_started_at: datetime | None = None
        get_live_state = getattr(db, "get_live_state", None)
        if get_live_state is not None:
            live_state = get_live_state(channel_id)
            live_started_at = getattr(live_state, "live_started_at", None)

        state = db.get_sync_state(channel_id)
        if state is not None:
            oldest = state.oldest_collected_id
            newest = state.newest_collected_id
            total = state.total_collected
        result.resumed_from_id = oldest
        stored_oldest = oldest
        stored_newest = newest

        def flush_batch() -> int:
            nonlocal oldest, newest, stored_oldest, stored_newest, total
            if not batch:
                return total
            inserted_now = db.insert_history_messages(batch)
            result.inserted += inserted_now
            ids = [row.message_id for row in batch]
            batch_min, batch_max = min(ids), max(ids)
            oldest = batch_min if oldest is None else min(oldest, batch_min)
            newest = batch_max if newest is None else max(newest, batch_max)
            stored_oldest = batch_min if stored_oldest is None else min(stored_oldest, batch_min)
            stored_newest = batch_max if stored_newest is None else max(stored_newest, batch_max)
            total = int(db.history_stats(channel_id)["count"])
            db.update_sync_state(
                channel_id,
                oldest_collected_id=oldest,
                newest_collected_id=newest,
                total_collected=total,
                status="in_progress",
                last_error=None,
                synced_at=datetime.now(timezone.utc),
            )
            db.commit()
            batch.clear()
            return total

        async for msg in client.iter_messages(entity, limit=limit, offset_id=oldest or 0):
            result.fetched += 1
            mid = int(msg.id)
            if is_forwarded_message(msg):
                result.skipped_forwarded += 1
                oldest = mid if oldest is None else min(oldest, mid)
                newest = mid if newest is None else max(newest, mid)
                continue
            published = getattr(msg, "date", None)
            if live_started_at is not None and published is not None and published >= live_started_at:
                # Monitoring has already started for this channel; newer posts belong to live.
                result.skipped_live += 1
                oldest = mid if oldest is None else min(oldest, mid)
                newest = mid if newest is None else max(newest, mid)
                continue
            batch.append(
                MessageRow(
                    channel_id=channel_id,
                    message_id=mid,
                    text=_message_text(msg),
                    published_at=published,
                    received_at=received,
                    edited_at=getattr(msg, "edit_date", None),
                )
            )
            if len(batch) >= max(1, settings.collect_batch_size):
                flush_batch()

        flush_batch()
        total = int(db.history_stats(channel_id)["count"])
        db.update_sync_state(
            channel_id,
            oldest_collected_id=oldest,
            newest_collected_id=newest,
            total_collected=total,
            status="ok",
            last_error=None,
            synced_at=datetime.now(timezone.utc),
        )
        db.commit()
        result.status = "ok"
    except Exception as exc:  # noqa: BLE001 - error is recorded per source
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        result.status = "error"
        result.error = describe_error(exc)
        if channel_id is not None:
            try:
                state = db.get_sync_state(channel_id)
                oldest = state.oldest_collected_id if state else oldest
                newest = state.newest_collected_id if state else newest
                total = state.total_collected if state else total
                db.update_sync_state(
                    channel_id,
                    oldest_collected_id=oldest,
                    newest_collected_id=newest,
                    total_collected=total,
                    status="error",
                    last_error=result.error,
                    synced_at=datetime.now(timezone.utc),
                )
                db.commit()
            except Exception:  # noqa: BLE001 - best effort only
                try:
                    db.rollback()
                except Exception:  # noqa: BLE001
                    pass
    result.skipped_existing = max(
        0, result.fetched - result.inserted - result.skipped_forwarded - result.skipped_live
    )
    result.oldest_stored_id = stored_oldest if stored_oldest is not None else oldest
    result.newest_stored_id = stored_newest if stored_newest is not None else newest
    result.total_in_db = total
    result.duration_s = round(time.perf_counter() - started, 2)
    return result
