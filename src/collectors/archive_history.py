"""Full-history archive collector for the active channels.

Reads every available message of a channel from newest to oldest into the
separate ``history_archive`` schema. Checkpoints commit together with each
batch, so an interrupted run resumes from the oldest stored message id.
Forwarded posts are kept with ``is_forwarded = TRUE`` (the signal extractor
ignores them) so the archive is a complete raw history of the channel.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from telethon.errors import FloodWaitError

from src.collectors.telegram import describe_error, is_forwarded_message
from src.config import PROJECT_ROOT, Settings
from src.database.history_archive import ArchiveMessageRow

CHANNELS_FILE = PROJECT_ROOT / "channels.md"
_ACTIVE_SOURCE_RE = re.compile(r"^\d+\.\s+`@([^`]+)`")
_ACTIVE_ID_RE = re.compile(r"^\d+\.\s+.*`(\d+)`")


@dataclass
class ArchiveCollectResult:
    source: str
    channel_id: int | None = None
    username: str | None = None
    title: str | None = None
    status: str = "error"
    fetched: int = 0
    stored: int = 0
    pages_fetched: int = 0
    total_in_archive: int = 0
    telegram_total: int | None = None
    resumed_from_id: int | None = None
    oldest_id: int | None = None
    newest_id: int | None = None
    duration_s: float = 0.0
    error: str | None = None


def active_sources_from_channels_md(path: Path | str = CHANNELS_FILE) -> list[str | int]:
    """Return the active channel list from ``channels.md`` in file order."""
    text = Path(path).read_text(encoding="utf-8")
    out: list[str | int] = []
    for line in text.splitlines():
        match = _ACTIVE_SOURCE_RE.match(line)
        if match:
            out.append(match.group(1))
            continue
        match = _ACTIVE_ID_RE.match(line)
        if match:
            out.append(int(match.group(1)))
    return out


def _message_text(msg: Any) -> str | None:
    text = getattr(msg, "text", None)
    if isinstance(text, str) and text != "":
        return text
    return None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _archive_row(channel_id: int, msg: Any, archived_at: datetime) -> ArchiveMessageRow:
    return ArchiveMessageRow(
        channel_id=channel_id,
        message_id=int(msg.id),
        text=_message_text(msg),
        published_at=getattr(msg, "date", None),
        edited_at=getattr(msg, "edit_date", None),
        archived_at=archived_at,
        is_forwarded=is_forwarded_message(msg),
    )


def _record_state(
    db: Any,
    channel_id: int,
    *,
    username: str | None,
    title: str | None,
    oldest: int | None,
    newest: int | None,
    total: int,
    telegram_total: int | None,
    status: str,
    started_at: datetime | None,
    completed_at: datetime | None = None,
    last_error: str | None = None,
) -> None:
    db.update_sync_state(
        channel_id,
        username=username,
        title=title,
        oldest_collected_id=oldest,
        newest_collected_id=newest,
        total_collected=total,
        telegram_total=telegram_total,
        status=status,
        last_error=last_error,
        started_at=started_at,
        completed_at=completed_at,
        synced_at=_utcnow(),
    )


async def collect_archive_channel(
    client: Any,
    db: Any,
    source: str | int,
    *,
    settings: Settings,
) -> ArchiveCollectResult:
    """Collect all available history of one channel into the archive schema."""
    started = time.perf_counter()
    result = ArchiveCollectResult(source=str(source))
    channel_id: int | None = None
    username: str | None = None
    title: str | None = None
    oldest: int | None = None
    newest: int | None = None
    total = 0
    telegram_total: int | None = None
    started_at: datetime | None = None
    try:
        entity = await client.get_entity(source)
        channel_id = int(entity.id)
        username = getattr(entity, "username", None)
        if not username and isinstance(source, str):
            username = source.lstrip("@") or None
        title = getattr(entity, "title", None)
        result.channel_id = channel_id
        result.username = username
        result.title = title

        db.upsert_source(channel_id, username=username, title=title)
        state = db.get_sync_state(channel_id)
        if state is not None and state.status == "complete":
            db.commit()
            result.status = "already_complete"
            result.total_in_archive = state.total_collected
            result.telegram_total = state.telegram_total
            result.oldest_id = state.oldest_collected_id
            result.newest_id = state.newest_collected_id
            result.duration_s = round(time.perf_counter() - started, 2)
            return result

        if state is not None:
            oldest = state.oldest_collected_id
            newest = state.newest_collected_id
            total = state.total_collected
            telegram_total = state.telegram_total
            started_at = state.started_at
        if started_at is None:
            started_at = _utcnow()
        result.resumed_from_id = oldest

        delay = max(0.0, float(settings.history_archive_request_delay_seconds))
        page_size = max(1, int(settings.history_archive_page_size))
        commit_size = max(1, int(settings.history_archive_commit_size))

        # Cheap total count used only for progress/audit; failures are not fatal.
        try:
            quick = await client.get_messages(entity, limit=0)
            total_attr = getattr(quick, "total", None)
            if total_attr is not None:
                telegram_total = int(total_attr)
            if delay:
                await asyncio.sleep(delay)
        except FloodWaitError as exc:
            wait_s = float(getattr(exc, "seconds", 0) or 0) + 5.0
            await asyncio.sleep(wait_s)
        except Exception:  # noqa: BLE001 - count is optional
            pass

        result.telegram_total = telegram_total
        _record_state(
            db, channel_id, username=username, title=title,
            oldest=oldest, newest=newest, total=total,
            telegram_total=telegram_total, status="running",
            started_at=started_at,
        )
        db.commit()

        pending: list[ArchiveMessageRow] = []
        pending_min: int | None = None
        pending_max: int | None = None
        cursor = oldest

        def flush_pending() -> None:
            nonlocal total, oldest, newest, pending_min, pending_max
            if not pending:
                return
            inserted = int(db.insert_archive_messages(pending))
            result.stored += inserted
            total += inserted
            if pending_min is not None:
                oldest = pending_min if oldest is None else min(oldest, pending_min)
            if pending_max is not None:
                newest = pending_max if newest is None else max(newest, pending_max)
            _record_state(
                db, channel_id, username=username, title=title,
                oldest=oldest, newest=newest, total=total,
                telegram_total=telegram_total, status="running",
                started_at=started_at,
            )
            db.commit()
            pending.clear()
            pending_min = None
            pending_max = None

        while True:
            try:
                page = await client.get_messages(
                    entity, limit=page_size, offset_id=cursor or 0
                )
            except FloodWaitError as exc:
                wait_s = float(getattr(exc, "seconds", 0) or 0) + 5.0
                await asyncio.sleep(wait_s)
                continue
            batch = list(page)
            if delay:
                await asyncio.sleep(delay)
            result.pages_fetched += 1
            if not batch:
                break
            result.fetched += len(batch)
            archived_at = _utcnow()
            page_min: int | None = None
            for msg in batch:
                mid = int(msg.id)
                pending.append(_archive_row(channel_id, msg, archived_at))
                pending_min = mid if pending_min is None else min(pending_min, mid)
                pending_max = mid if pending_max is None else max(pending_max, mid)
                page_min = mid if page_min is None else min(page_min, mid)
            if page_min is not None:
                cursor = page_min if cursor is None else min(cursor, page_min)
            if len(pending) >= commit_size:
                flush_pending()
            if len(batch) < page_size:
                break

        flush_pending()
        completed_at = _utcnow()
        _record_state(
            db, channel_id, username=username, title=title,
            oldest=oldest, newest=newest, total=total,
            telegram_total=telegram_total, status="complete",
            started_at=started_at, completed_at=completed_at,
        )
        db.commit()
        result.status = "complete"
        result.total_in_archive = total
        result.oldest_id = oldest
        result.newest_id = newest
    except Exception as exc:  # noqa: BLE001 - error recorded per channel
        result.status = "error"
        result.error = describe_error(exc)
        if channel_id is not None and db is not None:
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            try:
                state = db.get_sync_state(channel_id)
                if state is not None:
                    oldest = state.oldest_collected_id
                    newest = state.newest_collected_id
                    total = state.total_collected
                    telegram_total = state.telegram_total
                    started_at = state.started_at
                _record_state(
                    db, channel_id, username=username, title=title,
                    oldest=oldest, newest=newest, total=total,
                    telegram_total=telegram_total, status="error",
                    started_at=started_at, last_error=result.error,
                )
                db.commit()
            except Exception:  # noqa: BLE001 - best effort only
                try:
                    db.rollback()
                except Exception:  # noqa: BLE001
                    pass
    result.total_in_archive = total
    result.oldest_id = oldest
    result.newest_id = newest
    result.telegram_total = telegram_total
    result.duration_s = round(time.perf_counter() - started, 2)
    return result


async def collect_archive_sources(
    client: Any,
    db: Any,
    sources: Iterable[str | int],
    *,
    settings: Settings,
    on_result: Any | None = None,
) -> list[ArchiveCollectResult]:
    """Collect channels sequentially, pacing between sources."""
    items = list(sources)
    results: list[ArchiveCollectResult] = []
    for index, source in enumerate(items):
        result = await collect_archive_channel(client, db, source, settings=settings)
        results.append(result)
        if on_result is not None:
            on_result(result)
        if index < len(items) - 1 and settings.probe_delay_seconds > 0:
            await asyncio.sleep(settings.probe_delay_seconds)
    return results
