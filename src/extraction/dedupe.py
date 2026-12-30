"""Detect exact copies and probable similar setups without deleting raw rows.

Two concepts stay separate:
- ingestion dedupe is enforced by message/signal unique keys;
- signal similarity marks duplicate_of/duplicate_reason on derived rows.

Rules are conservative: same full instrument identity (base, quote, market
type, asset class), side, entry type, entry/stop/extra-stop levels, target
values *and* target units, within 1 hour on the same channel or 24 hours across
channels. There is no transitive union grouping: each row is compared directly
with canonical rows, so A~B and B~C can never mark C as a duplicate of A.
The earliest posted matching row is only a deterministic representative, not a
claim about who published the trade first.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

SAME_CHANNEL_WINDOW = timedelta(hours=1)
CROSS_CHANNEL_WINDOW = timedelta(hours=24)
LEVEL_TOLERANCE = 0.01

KINDS = ("history", "live")


@dataclass(frozen=True)
class DedupeStats:
    scanned: int = 0
    groups: int = 0
    duplicates: int = 0


def _levels(row: dict[str, Any]) -> tuple[tuple[float, ...], float, tuple[float, ...], tuple[tuple[str, float], ...]]:
    entries = tuple(sorted(float(x) for x in (row.get("entries") or [])))
    stop_loss = float(row["stop_loss"])
    extra_stops = tuple(sorted(float(x) for x in (row.get("extra_stops") or [])))
    targets: list[tuple[str, float]] = []
    for target in row.get("targets") or []:
        if isinstance(target, dict):
            unit = str(target.get("unit") or "price")
            value = float(target["value"])
        else:
            unit, value = "price", float(target)
        targets.append((unit, value))
    return entries, stop_loss, extra_stops, tuple(sorted(targets))


def _instrument_identity(row: dict[str, Any]) -> tuple[str, str, str, str]:
    base = str(row.get("base_asset") or row.get("symbol") or "").upper()
    quote = str(row.get("quote_asset") or "?").upper()
    market = str(row.get("market_type") or "UNKNOWN").upper()
    asset_class = str(row.get("asset_class") or "UNKNOWN").upper()
    return base, quote, market, asset_class


def _close(a: float, b: float, tolerance: float) -> bool:
    return abs(a - b) <= tolerance * max(abs(a), abs(b), 1e-12)


def _levels_match(levels_a: tuple[Any, ...], levels_b: tuple[Any, ...], tolerance: float) -> bool:
    entries_a, stop_a, extra_a, targets_a = levels_a
    entries_b, stop_b, extra_b, targets_b = levels_b
    if len(entries_a) != len(entries_b) or len(extra_a) != len(extra_b):
        return False
    if len(targets_a) != len(targets_b):
        return False
    if not _close(stop_a, stop_b, tolerance):
        return False
    if [u for u, _ in targets_a] != [u for u, _ in targets_b]:
        return False
    return (
        all(_close(x, y, tolerance) for x, y in zip(entries_a, entries_b))
        and all(_close(x, y, tolerance) for x, y in zip(extra_a, extra_b))
        and all(_close(x, y, tolerance) for (_, x), (_, y) in zip(targets_a, targets_b))
    )


def _is_direct_match(
    a: dict[str, Any],
    b: dict[str, Any],
    levels_a: tuple[Any, ...],
    levels_b: tuple[Any, ...],
) -> bool:
    if a.get("published_at") is None or b.get("published_at") is None:
        return False
    if _instrument_identity(a) != _instrument_identity(b):
        return False
    if str(a.get("side")) != str(b.get("side")):
        return False
    if str(a.get("entry_type")) != str(b.get("entry_type")):
        return False
    same_channel = int(a["channel_id"]) == int(b["channel_id"])
    window = SAME_CHANNEL_WINDOW if same_channel else CROSS_CHANNEL_WINDOW
    if abs(b["published_at"] - a["published_at"]) > window:
        return False
    return _levels_match(levels_a, levels_b, LEVEL_TOLERANCE)


def _sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
    published = row.get("published_at")
    return (
        published is None,
        published if published is not None else datetime(1970, 1, 1, tzinfo=timezone.utc),
        int(row.get("message_id") or 0),
        int(row["id"]),
    )


def find_duplicates(rows: list[dict[str, Any]]) -> tuple[dict[int, tuple[int, str]], DedupeStats]:
    """Return duplicate id -> (canonical id, reason) using conservative rules.

    Each row is compared directly against canonical rows only. A row that does
    not directly match an earlier canonical row becomes canonical itself, which
    prevents unsafe transitive chains. Exact copies and near similarities use
    distinct neutral reason names.
    """
    ordered = sorted(rows, key=_sort_key)
    levels = {int(row["id"]): _levels(row) for row in ordered}
    buckets: dict[tuple[Any, ...], list[int]] = {}
    for index, row in enumerate(ordered):
        if row.get("published_at") is None:
            continue
        key = (
            _instrument_identity(row), str(row.get("side")), str(row.get("entry_type")),
        )
        buckets.setdefault(key, []).append(index)

    duplicates: dict[int, tuple[int, str]] = {}
    group_members: dict[int, int] = {}
    canonical_indices: list[int] = []

    for indices in buckets.values():
        canonical_for_bucket: list[int] = []
        for idx in indices:
            row = ordered[idx]
            if row.get("explicit_repeat"):
                # A channel explicitly re-opened the same setup for another
                # entry; keep it as its own canonical opportunity.
                canonical_for_bucket.append(idx)
                canonical_indices.append(idx)
                continue
            chosen: int | None = None
            for cidx in canonical_for_bucket:
                cand = ordered[cidx]
                if _is_direct_match(cand, row, levels[int(cand["id"])], levels[int(row["id"])]):
                    chosen = cidx
                    break
            if chosen is None:
                canonical_for_bucket.append(idx)
                canonical_indices.append(idx)
                continue
            canonical = ordered[chosen]
            canonical_levels = levels[int(canonical["id"])]
            member_levels = levels[int(row["id"])]
            exact = member_levels == canonical_levels
            same_channel = int(row["channel_id"]) == int(canonical["channel_id"])
            scope = "same_channel" if same_channel else "cross_channel"
            kind = "exact_duplicate" if exact else "near_similarity"
            duplicates[int(row["id"])] = (int(canonical["id"]), f"{scope}_{kind}")
            group_members[chosen] = group_members.get(chosen, 0) + 1

    stats = DedupeStats(
        scanned=len(ordered),
        groups=len(group_members),
        duplicates=len(duplicates),
    )
    return duplicates, stats


def dedupe_signals(db: Any, *, kind: str, apply: bool = True) -> DedupeStats:
    """Find duplicates in one signal table and optionally store the marks."""
    if kind not in KINDS:
        raise ValueError(f"Unknown signal kind: {kind}")
    rows = db.list_signals_for_dedupe(kind)
    duplicates, stats = find_duplicates(rows)
    if apply:
        db.apply_signal_duplicates(kind, duplicates)
    return stats


def _incremental_live(db: Any, channel_id: int, message_id: int) -> DedupeStats | None:
    if not all(
        hasattr(db, name)
        for name in (
            "list_signals_for_messages", "list_signals_for_dedupe",
            "list_signals_by_ids", "list_duplicate_children",
        )
    ):
        return None
    anchor_map = db.list_signals_for_messages("live", channel_id, [message_id])
    raw_anchor = anchor_map.get(message_id)
    if raw_anchor is None or raw_anchor.get("published_at") is None:
        return None
    published = raw_anchor["published_at"]
    window_rows = db.list_signals_for_dedupe(
        "live",
        since=published - CROSS_CHANNEL_WINDOW,
        until=published + CROSS_CHANNEL_WINDOW,
    )
    anchor = next(
        (row for row in window_rows if int(row["id"]) == int(raw_anchor["id"])),
        None,
    )
    if anchor is None:
        return None
    anchor_levels = _levels(anchor)
    levels = {int(anchor["id"]): anchor_levels}
    matches: list[dict[str, Any]] = []
    for row in window_rows:
        if int(row["id"]) == int(anchor["id"]):
            continue
        row_levels = _levels(row)
        levels[int(row["id"])] = row_levels
        if _is_direct_match(anchor, row, anchor_levels, row_levels):
            matches.append(row)
    affected: set[int] = {int(anchor["id"])}
    canonical_ids: set[int] = {int(anchor["id"])}
    for row in matches:
        affected.add(int(row["id"]))
        if row.get("duplicate_of") is not None:
            affected.add(int(row["duplicate_of"]))
            canonical_ids.add(int(row["duplicate_of"]))
        else:
            canonical_ids.add(int(row["id"]))
    children = db.list_duplicate_children("live", canonical_ids)
    for child in children:
        affected.add(int(child["id"]))
    rows = db.list_signals_by_ids("live", affected)
    duplicates, stats = find_duplicates(rows)
    db.apply_signal_duplicates("live", duplicates, scope_ids=affected)
    return stats


def refresh_signal_duplicates(
    db: Any,
    *,
    kind: str,
    channel_id: int | None = None,
    message_id: int | None = None,
) -> DedupeStats | None:
    """Refresh duplicate marks; use a local neighborhood for a single live insert."""
    if not hasattr(db, "list_signals_for_dedupe") and not hasattr(db, "list_signals_for_messages"):
        return None
    if kind == "live" and channel_id is not None and message_id is not None:
        incremental = _incremental_live(db, channel_id, message_id)
        if incremental is not None:
            return incremental
    if hasattr(db, "list_signals_for_dedupe") and hasattr(db, "apply_signal_duplicates"):
        return dedupe_signals(db, kind=kind, apply=True)
    return None
