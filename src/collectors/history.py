"""Historical backfill collector: reads messages newest->older into history tables.

Resume support: progress is committed every batch together with
``history_sync_state`` (``oldest_collected_id`` = lowest message id fetched so
far). The next run continues with ``offset_id=<oldest_collected_id>``.
A run is marked ``complete`` only when Telegram's iterator ended naturally;
hitting a limit marks it ``partial`` and an exception marks it ``error``.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from telethon.errors import FloodWaitError

from src.collectors.telegram import (
    describe_error,
    is_channel_entity,
    is_forwarded_message,
    message_text,
)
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
    status: str = "partial"  # complete / partial / already_complete / error
    complete: bool = False
    error: str | None = None


def _message_text(msg: Any) -> str | None:
    return message_text(msg)


async def collect_history(
    client: Any,
    db: Any,
    source: str | int,
    *,
    limit: int | None,
    settings: Settings,
    received_at: datetime | None = None,
    full: bool = False,
) -> CollectResult:
    """Fetch messages for one source and persist them batch by batch."""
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
    effective_limit = None if full else limit
    try:
        if effective_limit is not None and effective_limit <= 0:
            raise ValueError("limit must be greater than zero")
        entity = await client.get_entity(source)
        if not is_channel_entity(entity):
            raise ValueError("source is not a channel")
        channel_id = int(entity.id)
        result.channel_id = channel_id
        result.title = getattr(entity, "title", None)
        username = getattr(entity, "username", None)
        if not username and isinstance(source, str):
            username = source.lstrip("@") or None
        db.upsert_source(channel_id, username=username, title=result.title)
        db.commit()

        state = db.get_sync_state(channel_id)
        if state is not None and getattr(state, "status", None) == "complete":
            stats = db.history_stats(channel_id)
            result.status = "already_complete"
            result.complete = True
            result.oldest_stored_id = state.oldest_collected_id
            result.newest_stored_id = state.newest_collected_id
            result.total_in_db = int(stats["count"])
            result.complete = True
            result.duration_s = round(time.perf_counter() - started, 2)
            return result
        if state is not None:
            oldest = state.oldest_collected_id
            newest = state.newest_collected_id
            total = state.total_collected
        result.resumed_from_id = oldest
        stored_oldest = oldest
        stored_newest = newest

        live_started_at: datetime | None = None
        get_live_state = getattr(db, "get_live_state", None)
        if get_live_state is not None:
            live_state = get_live_state(channel_id)
            live_started_at = getattr(live_state, "live_started_at", None)

        def advance_bounds(mid: int) -> None:
            nonlocal oldest, newest
            oldest = mid if oldest is None else min(oldest, mid)
            newest = mid if newest is None else max(newest, mid)

        def flush_batch() -> int:
            nonlocal total, stored_oldest, stored_newest
            if not batch:
                return total
            inserted_now = db.insert_history_messages(batch)
            result.inserted += inserted_now
            for row in batch:
                advance_bounds(row.message_id)
                stored_oldest = (
                    row.message_id if stored_oldest is None else min(stored_oldest, row.message_id)
                )
                stored_newest = (
                    row.message_id if stored_newest is None else max(stored_newest, row.message_id)
                )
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

        exhausted = False
        flood_retries = 0
        while True:
            try:
                async for msg in client.iter_messages(
                    entity, limit=effective_limit, offset_id=oldest or 0
                ):
                    result.fetched += 1
                    mid = int(msg.id)
                    forwarded = is_forwarded_message(msg)
                    if forwarded:
                        result.skipped_forwarded += 1
                    published = getattr(msg, "date", None)
                    if (
                        live_started_at is not None
                        and published is not None
                        and published >= live_started_at
                    ):
                        # Monitoring has already started; newer posts belong to live.
                        result.skipped_live += 1
                        advance_bounds(mid)
                        continue
                    batch.append(
                        MessageRow(
                            channel_id=channel_id,
                            message_id=mid,
                            text=_message_text(msg),
                            published_at=published,
                            received_at=received,
                            edited_at=getattr(msg, "edit_date", None),
                            is_forwarded=forwarded,
                            origin="backfill",
                        )
                    )
                    if len(batch) >= max(1, settings.collect_batch_size):
                        flush_batch()
                    if effective_limit is not None and result.fetched >= effective_limit:
                        break
                else:
                    exhausted = True
                break
            except FloodWaitError as exc:
                batch.clear()
                db.rollback()
                state = db.get_sync_state(channel_id)
                if state is not None:
                    oldest = state.oldest_collected_id
                    newest = state.newest_collected_id
                    total = state.total_collected
                    stored_oldest = oldest
                    stored_newest = newest
                flood_retries += 1
                if flood_retries > 5:
                    raise
                await asyncio.sleep(float(getattr(exc, "seconds", 0) or 0) + 1.0)

        flush_batch()
        total = int(db.history_stats(channel_id)["count"])
        # A limited run that consumed its full limit may have more older messages.
        is_complete = exhausted and (effective_limit is None or result.fetched < effective_limit)
        result.status = "complete" if is_complete else "partial"
        result.complete = is_complete
        db.update_sync_state(
            channel_id,
            oldest_collected_id=oldest,
            newest_collected_id=newest,
            total_collected=total,
            status=result.status,
            last_error=None,
            synced_at=datetime.now(timezone.utc),
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001 - error is recorded per source
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        result.status = "error"
        result.complete = False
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
        0,
        result.fetched - result.inserted - result.skipped_live,
    )
    result.oldest_stored_id = stored_oldest if stored_oldest is not None else oldest
    result.newest_stored_id = stored_newest if stored_newest is not None else newest
    result.total_in_db = total
    result.duration_s = round(time.perf_counter() - started, 2)
    return result
