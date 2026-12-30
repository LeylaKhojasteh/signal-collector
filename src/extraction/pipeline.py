"""Persist extracted signals into history_signals and live_signals.

Only complete signals are stored. Result updates, analysis and other messages
are ignored and are never written to the signal tables.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from .dedupe import refresh_signal_duplicates
from .parser import parse_signal

PARSER_VERSION = "8"


@dataclass(frozen=True)
class ExtractionStats:
    scanned: int = 0
    signals: int = 0
    incomplete: int = 0
    non_signal: int = 0
    inserted: int = 0


def _row_from_signal(
    channel_id: int,
    message_id: int,
    text: str,
    published_at: datetime | None,
    sig: Any,
) -> dict[str, Any]:
    return {
        "channel_id": channel_id,
        "message_id": message_id,
        "symbol": sig.symbol,
        "side": sig.side,
        "entry_type": sig.entry_type,
        "entries": list(sig.entries),
        "entry_note": sig.entry_note,
        "stop_loss": sig.stop_loss,
        "stop_note": sig.stop_note,
        "extra_stops": list(sig.extra_stops),
        "targets": [asdict(t) for t in sig.targets],
        "target_note": sig.target_note,
        "leverage": sig.leverage,
        "confidence": sig.confidence,
        "warnings": list(sig.warnings),
        "source_text": text,
        "published_at": published_at,
        "parser_version": PARSER_VERSION,
    }


def build_signal_row(
    channel_id: int,
    message_id: int,
    text: str | None,
    published_at: datetime | None,
) -> dict[str, Any] | None:
    """Return a DB row when the text is a complete signal, otherwise None."""
    if not text:
        return None
    result = parse_signal(text)
    if result.message_type != "SIGNAL" or result.signal is None:
        return None
    return _row_from_signal(channel_id, message_id, text, published_at, result.signal)


def _extract(db: Any, messages: list[dict[str, Any]], insert_method_name: str) -> ExtractionStats:
    rows: list[dict[str, Any]] = []
    incomplete = non_signal = 0
    for msg in messages:
        text = msg.get("text") or ""
        result = parse_signal(text)
        if result.message_type == "SIGNAL" and result.signal is not None:
            rows.append(
                _row_from_signal(
                    int(msg["channel_id"]), int(msg["message_id"]), text,
                    msg.get("published_at"), result.signal,
                )
            )
        elif result.message_type == "INCOMPLETE":
            incomplete += 1
        else:
            non_signal += 1
    insert = getattr(db, insert_method_name)
    inserted = int(insert(rows)) if rows else 0
    if inserted:
        kind = "live" if insert_method_name == "insert_live_signals" else "history"
        refresh_signal_duplicates(db, kind=kind)
    return ExtractionStats(
        scanned=len(messages),
        signals=len(rows),
        incomplete=incomplete,
        non_signal=non_signal,
        inserted=inserted,
    )


def extract_history_signals(db: Any, *, channel_id: int | None = None) -> ExtractionStats:
    """Extract signals from stored history_messages into history_signals."""
    messages = db.list_unprocessed_history_messages(channel_id)
    return _extract(db, messages, "insert_history_signals")


def extract_live_signals(db: Any, *, channel_id: int | None = None) -> ExtractionStats:
    """Extract signals from stored live_messages into live_signals."""
    messages = db.list_unprocessed_live_messages(channel_id)
    return _extract(db, messages, "insert_live_signals")


def extract_archive_signals(db: Any, *, channel_id: int | None = None) -> ExtractionStats:
    """Extract signals from the separate history archive into archive.signals."""
    messages = db.list_unprocessed_archive_messages(channel_id)
    rows: list[dict[str, Any]] = []
    incomplete = non_signal = 0
    for msg in messages:
        text = msg.get("text") or ""
        result = parse_signal(text)
        if result.message_type == "SIGNAL" and result.signal is not None:
            rows.append(
                _row_from_signal(
                    int(msg["channel_id"]), int(msg["message_id"]), text,
                    msg.get("published_at"), result.signal,
                )
            )
        elif result.message_type == "INCOMPLETE":
            incomplete += 1
        else:
            non_signal += 1
    inserted = int(db.insert_archive_signals(rows)) if rows else 0
    return ExtractionStats(
        scanned=len(messages),
        signals=len(rows),
        incomplete=incomplete,
        non_signal=non_signal,
        inserted=inserted,
    )


def store_live_signal(
    db: Any,
    channel_id: int,
    message_id: int,
    text: str | None,
    published_at: datetime | None,
) -> bool:
    """Store one live signal if the message text is a complete signal (first write wins)."""
    row = build_signal_row(channel_id, message_id, text, published_at)
    if row is None:
        return False
    inserted = bool(db.insert_live_signal(row))
    if inserted:
        refresh_signal_duplicates(db, kind="live")
    return inserted
