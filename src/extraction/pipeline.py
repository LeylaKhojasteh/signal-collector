"""Persist extracted signals and versioned parser re-extraction.

Only complete, valid signals are stored. Raw messages keep their parser status,
reasons and parsed parser version so re-extraction is idempotent and resumable.
Historical derived signals can be corrected in place; live observations keep
their original signal row and store corrected interpretations separately.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from .dedupe import refresh_signal_duplicates
from .parser import parse_signal

PARSER_VERSION = "10"
DEFAULT_EXTRACTION_BATCH_SIZE = 500


@dataclass(frozen=True)
class ExtractionStats:
    scanned: int = 0
    signals: int = 0
    incomplete: int = 0
    non_signal: int = 0
    inserted: int = 0
    unchanged: int = 0
    updated: int = 0
    removed: int = 0
    newly_accepted: int = 0
    newly_rejected: int = 0


def _row_from_signal(
    channel_id: int,
    message_id: int,
    text: str,
    published_at: datetime | None,
    sig: Any,
    *,
    available_at: datetime | None = None,
    signal_origin: str | None = None,
    extra_warnings: list[str] | None = None,
) -> dict[str, Any]:
    row = {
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
        "warnings": [*sig.warnings, *(extra_warnings or [])],
        "source_text": text,
        "published_at": published_at,
        "parser_version": PARSER_VERSION,
        "base_asset": getattr(sig, "base_asset", None),
        "quote_asset": getattr(sig, "quote_asset", None),
        "market_type": getattr(sig, "market_type", None),
        "asset_class": getattr(sig, "asset_class", None),
        "exchange": getattr(sig, "exchange", None),
        "instrument_key": getattr(sig, "instrument_key", None),
        "signal_available_at": available_at if available_at is not None else published_at,
    }
    if signal_origin is not None:
        row["signal_origin"] = signal_origin
    return row


def build_signal_row(
    channel_id: int,
    message_id: int,
    text: str | None,
    published_at: datetime | None,
    *,
    available_at: datetime | None = None,
    signal_origin: str | None = None,
) -> dict[str, Any] | None:
    """Return a DB row when the text is a complete signal, otherwise None."""
    if not text:
        return None
    result = parse_signal(text)
    if result.message_type != "SIGNAL" or result.signal is None:
        return None
    return _row_from_signal(
        channel_id, message_id, text, published_at, result.signal,
        available_at=available_at, signal_origin=signal_origin,
    )


def _norm_targets(targets: Any) -> tuple[tuple[Any, ...], ...]:
    out = []
    for target in targets or []:
        if isinstance(target, dict):
            item = (
                target.get("value"), target.get("unit", "price"),
                target.get("label"), target.get("condition"),
            )
        else:
            item = (target, "price", None, None)
        out.append(item)
    return tuple(out)


def _signal_signature(row: dict[str, Any], *, include_availability: bool) -> tuple[Any, ...]:
    entries = tuple(float(x) for x in (row.get("entries") or []))
    extra_stops = tuple(float(x) for x in (row.get("extra_stops") or []))
    fields: tuple[Any, ...] = (
        row.get("symbol"), row.get("side"), row.get("entry_type"), entries,
        row.get("entry_note"), row.get("stop_loss"), row.get("stop_note"),
        extra_stops, _norm_targets(row.get("targets")), row.get("target_note"),
        row.get("leverage"), row.get("confidence"), tuple(row.get("warnings") or []),
        row.get("base_asset"), row.get("quote_asset"), row.get("market_type"),
        row.get("asset_class"), row.get("exchange"), row.get("instrument_key"),
    )
    if include_availability:
        fields += (row.get("signal_available_at"),)
    return fields


def _same_signal(old: dict[str, Any], new: dict[str, Any], *, include_availability: bool) -> bool:
    return (
        _signal_signature(old, include_availability=include_availability)
        == _signal_signature(new, include_availability=include_availability)
    )


def _json_safe_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: (value.isoformat() if isinstance(value, datetime) else value)
        for key, value in row.items()
    }


def _empty_stats() -> dict[str, int]:
    return {
        "scanned": 0, "signals": 0, "incomplete": 0, "non_signal": 0,
        "inserted": 0, "unchanged": 0, "updated": 0, "removed": 0,
        "newly_accepted": 0, "newly_rejected": 0,
    }


def _stats_from(c: dict[str, int]) -> ExtractionStats:
    return ExtractionStats(**c)


def _extract_versioned(
    db: Any,
    *,
    kind: str,
    channel_id: int | None,
    dry_run: bool,
    force: bool,
    batch_size: int,
) -> ExtractionStats:
    counts = _empty_stats()
    after: tuple[int, int] | None = None
    now = datetime.now(timezone.utc)
    changed = False
    while True:
        batch = db.list_messages_for_extraction(
            kind, PARSER_VERSION, channel_id=channel_id, force=force,
            after=after, limit=batch_size,
        )
        if not batch:
            break
        after = (int(batch[-1]["channel_id"]), int(batch[-1]["message_id"]))
        existing_by_key: dict[tuple[int, int], dict[str, Any]] = {}
        by_channel: dict[int, list[int]] = {}
        for msg in batch:
            by_channel.setdefault(int(msg["channel_id"]), []).append(int(msg["message_id"]))
        conflict_edits: dict[tuple[int, int], datetime] = {}
        live_text_conflicts: dict[tuple[int, int], list[tuple[str | None, str | None]]] = {}
        for cid, ids in by_channel.items():
            found = db.list_signals_for_messages(kind, cid, ids)
            for mid, row in found.items():
                existing_by_key[(cid, int(mid))] = row
            if kind == "history" and hasattr(db, "history_conflict_edit_times"):
                for mid, edited_at in db.history_conflict_edit_times(cid, ids).items():
                    conflict_edits[(cid, int(mid))] = edited_at
            if kind == "live" and hasattr(db, "live_text_conflicts"):
                for mid, pairs in db.live_text_conflicts(cid, ids).items():
                    live_text_conflicts[(cid, int(mid))] = pairs

        meta_rows: list[tuple[Any, ...]] = []
        history_upserts: list[dict[str, Any]] = []
        history_deletes: list[tuple[int, int]] = []
        history_version_updates: dict[int, list[int]] = {}
        live_inserts: list[dict[str, Any]] = []
        live_reparse_updates: list[tuple[Any, ...]] = []
        live_version_updates: dict[int, list[int]] = {}

        for msg in batch:
            cid = int(msg["channel_id"])
            mid = int(msg["message_id"])
            text = msg.get("text") or ""
            existing = existing_by_key.get((cid, mid))
            parse_text = text
            if kind == "live" and existing is not None and existing.get("source_text"):
                # Re-parse the observed text that produced the live signal, not
                # a later snapshot that may have been edited.
                parse_text = existing["source_text"]
            result = parse_signal(parse_text)
            status = result.message_type
            reasons = list(result.reasons)
            counts["scanned"] += 1
            if status == "SIGNAL" and result.signal is not None:
                counts["signals"] += 1
            elif status == "INCOMPLETE":
                counts["incomplete"] += 1
            else:
                counts["non_signal"] += 1
            meta_rows.append((cid, mid, status, reasons, PARSER_VERSION, now))
            live_extra_warnings: list[str] = []
            if (
                kind == "live"
                and status == "SIGNAL"
                and result.signal is not None
                and (cid, mid) in live_text_conflicts
            ):
                # An archived snapshot with a different ticker is an unresolved
                # instrument conflict, not a trustworthy accepted observation.
                for _existing_text, archive_text in live_text_conflicts[(cid, mid)]:
                    archived = parse_signal(archive_text or "")
                    if (
                        archived.message_type == "SIGNAL"
                        and archived.signal is not None
                        and archived.signal.symbol != result.signal.symbol
                    ):
                        live_extra_warnings.append("unresolved_symbol_conflict")
                        break

            if kind == "history":
                new_row = None
                if status == "SIGNAL" and result.signal is not None:
                    available_at = msg.get("edited_at") or msg.get("published_at")
                    extra_warnings: list[str] = []
                    conflict_edit = conflict_edits.get((cid, mid))
                    if conflict_edit is not None:
                        if available_at is None or conflict_edit > available_at:
                            available_at = conflict_edit
                        extra_warnings.append("archive_edit_conflict")
                    new_row = _row_from_signal(
                        cid, mid, parse_text, msg.get("published_at"), result.signal,
                        available_at=available_at, extra_warnings=extra_warnings,
                    )
                if existing is not None:
                    if new_row is not None:
                        if _same_signal(existing, new_row, include_availability=True):
                            counts["unchanged"] += 1
                            history_version_updates.setdefault(cid, []).append(mid)
                        else:
                            counts["updated"] += 1
                            history_upserts.append(new_row)
                            changed = True
                    else:
                        counts["newly_rejected"] += 1
                        counts["removed"] += 1
                        history_deletes.append((cid, mid))
                        changed = True
                else:
                    if new_row is not None:
                        counts["newly_accepted"] += 1
                        counts["inserted"] += 1
                        history_upserts.append(new_row)
                        changed = True
                    else:
                        counts["unchanged"] += 1
            else:
                if existing is None:
                    if status == "SIGNAL" and result.signal is not None:
                        # A signal newly accepted by re-extraction is clearly marked
                        # as derived later, not as an original live observation.
                        new_row = _row_from_signal(
                            cid, mid, parse_text, msg.get("published_at"), result.signal,
                            available_at=now, signal_origin="reparsed",
                            extra_warnings=live_extra_warnings,
                        )
                        counts["newly_accepted"] += 1
                        counts["inserted"] += 1
                        live_inserts.append(new_row)
                        changed = True
                    else:
                        counts["unchanged"] += 1
                    continue
                if existing.get("reparsed_parser_version") and existing.get("reparsed_status"):
                    effective_status = existing["reparsed_status"]
                    effective_sig = existing.get("reparsed_signal")
                else:
                    effective_status = "SIGNAL"
                    effective_sig = existing
                if status == "SIGNAL" and result.signal is not None:
                    new_row = _row_from_signal(
                        cid, mid, parse_text, msg.get("published_at"), result.signal,
                        available_at=now, signal_origin="live_observation",
                        extra_warnings=live_extra_warnings,
                    )
                    if effective_status == "SIGNAL" and effective_sig is not None and _same_signal(
                        effective_sig, new_row, include_availability=False
                    ):
                        counts["unchanged"] += 1
                        if existing.get("reparsed_parser_version") != PARSER_VERSION:
                            live_version_updates.setdefault(cid, []).append(mid)
                    else:
                        counts["updated"] += 1
                        live_reparse_updates.append(
                            (cid, mid, _json_safe_row(new_row), "SIGNAL", [], PARSER_VERSION, now)
                        )
                        changed = True
                else:
                    old_reasons = sorted(existing.get("reparsed_reasons") or []) if existing.get("reparsed_status") else []
                    if effective_status == "SIGNAL":
                        counts["newly_rejected"] += 1
                        counts["removed"] += 1
                        live_reparse_updates.append(
                            (cid, mid, None, status, reasons, PARSER_VERSION, now)
                        )
                        changed = True
                    elif old_reasons == sorted(reasons):
                        counts["unchanged"] += 1
                        if existing.get("reparsed_parser_version") != PARSER_VERSION:
                            live_version_updates.setdefault(cid, []).append(mid)
                    else:
                        counts["updated"] += 1
                        live_reparse_updates.append(
                            (cid, mid, None, status, reasons, PARSER_VERSION, now)
                        )
                        changed = True

        if not dry_run:
            if history_upserts:
                db.upsert_history_signals(history_upserts)
            if history_deletes:
                db.delete_history_signals(history_deletes)
            for cid, ids in history_version_updates.items():
                db.mark_history_signals_version(cid, ids, PARSER_VERSION)
            if live_inserts:
                db.insert_live_signals(live_inserts)
            for (cid, mid, sig, status, reasons, version, at) in live_reparse_updates:
                db.update_live_signal_reparse(
                    cid, mid, reparsed_signal=sig, reparsed_status=status,
                    reparsed_reasons=reasons, parser_version=version, reparsed_at=at,
                )
            if live_version_updates and hasattr(db, "mark_live_signals_reparsed_version"):
                for cid, ids in live_version_updates.items():
                    db.mark_live_signals_reparsed_version(cid, ids, PARSER_VERSION)
            db.mark_messages_parsed(kind, meta_rows)
            db.commit()
        if len(batch) < batch_size:
            break
    if not dry_run and changed and hasattr(db, "list_signals_for_dedupe"):
        from .dedupe import dedupe_signals

        dedupe_signals(db, kind=kind, apply=True)
        db.commit()
    return _stats_from(counts)


def _extract_legacy(db: Any, messages: list[dict[str, Any]], insert_method_name: str) -> ExtractionStats:
    """Compatibility path for lightweight test doubles without versioned methods."""
    rows: list[dict[str, Any]] = []
    incomplete = non_signal = 0
    is_live = insert_method_name == "insert_live_signals"
    for msg in messages:
        text = msg.get("text") or ""
        result = parse_signal(text)
        if result.message_type == "SIGNAL" and result.signal is not None:
            if is_live:
                available_at = msg.get("received_at") or msg.get("published_at")
            else:
                available_at = msg.get("edited_at") or msg.get("published_at")
            rows.append(
                _row_from_signal(
                    int(msg["channel_id"]), int(msg["message_id"]), text,
                    msg.get("published_at"), result.signal,
                    available_at=available_at,
                    signal_origin="live_observation" if is_live else None,
                )
            )
        elif result.message_type == "INCOMPLETE":
            incomplete += 1
        else:
            non_signal += 1
    insert = getattr(db, insert_method_name)
    inserted = int(insert(rows)) if rows else 0
    if inserted:
        kind = "live" if is_live else "history"
        refresh_signal_duplicates(db, kind=kind)
    return ExtractionStats(
        scanned=len(messages),
        signals=len(rows),
        incomplete=incomplete,
        non_signal=non_signal,
        inserted=inserted,
        newly_accepted=inserted,
    )


def extract_history_signals(
    db: Any,
    *,
    channel_id: int | None = None,
    dry_run: bool = False,
    force: bool = False,
    batch_size: int = DEFAULT_EXTRACTION_BATCH_SIZE,
) -> ExtractionStats:
    """Extract or re-extract history signals from stored history messages."""
    if hasattr(db, "list_messages_for_extraction"):
        return _extract_versioned(
            db, kind="history", channel_id=channel_id, dry_run=dry_run,
            force=force, batch_size=batch_size,
        )
    messages = db.list_unprocessed_history_messages(channel_id)
    return _extract_legacy(db, messages, "insert_history_signals")


def extract_live_signals(
    db: Any,
    *,
    channel_id: int | None = None,
    dry_run: bool = False,
    force: bool = False,
    batch_size: int = DEFAULT_EXTRACTION_BATCH_SIZE,
) -> ExtractionStats:
    """Extract or re-extract live signals, preserving original live observations."""
    if hasattr(db, "list_messages_for_extraction"):
        stats = _extract_versioned(
            db, kind="live", channel_id=channel_id, dry_run=dry_run,
            force=force, batch_size=batch_size,
        )
        if not dry_run and hasattr(db, "recover_missing_live_availability"):
            db.recover_missing_live_availability()
            db.commit()
        return stats
    messages = db.list_unprocessed_live_messages(channel_id)
    return _extract_legacy(db, messages, "insert_live_signals")


def store_live_signal(
    db: Any,
    channel_id: int,
    message_id: int,
    text: str | None,
    published_at: datetime | None,
    *,
    available_at: datetime | None = None,
) -> bool:
    """Store one live signal only for an existing non-forwarded live message (first write wins)."""
    message = None
    getter = getattr(db, "get_live_message", None)
    if getter is not None:
        message = getter(channel_id, message_id)
        if message is None:
            return False
        if message.get("is_forwarded"):
            return False
    if available_at is None and message is not None:
        available_at = message.get("received_at") or message.get("edited_at")
    row = build_signal_row(
        channel_id, message_id, text, published_at,
        available_at=available_at, signal_origin="live_observation",
    )
    if row is None:
        return False
    inserted = bool(db.insert_live_signal(row))
    if inserted:
        refresh_signal_duplicates(
            db, kind="live", channel_id=channel_id, message_id=message_id
        )
    return inserted
