"""Detect copied signals and keep the earliest posted row as canonical.

Duplicates are marked on the signal rows (duplicate_of / duplicate_reason) so
the raw history and live observations are preserved. The unique_* views in the
database expose only canonical rows.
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


def _levels(row: dict[str, Any]) -> tuple[tuple[float, ...], float, tuple[float, ...]]:
    entries = tuple(sorted(float(x) for x in (row.get("entries") or [])))
    stop_loss = float(row["stop_loss"])
    targets = tuple(sorted(
        float(t["value"]) if isinstance(t, dict) else float(t)
        for t in (row.get("targets") or [])
    ))
    return entries, stop_loss, targets


def _close(a: float, b: float, tolerance: float) -> bool:
    return abs(a - b) <= tolerance * max(abs(a), abs(b), 1e-12)


def _levels_match(levels_a: tuple[Any, ...], levels_b: tuple[Any, ...], tolerance: float) -> bool:
    entries_a, stop_a, targets_a = levels_a
    entries_b, stop_b, targets_b = levels_b
    if len(entries_a) != len(entries_b) or len(targets_a) != len(targets_b):
        return False
    if not _close(stop_a, stop_b, tolerance):
        return False
    return (
        all(_close(x, y, tolerance) for x, y in zip(entries_a, entries_b))
        and all(_close(x, y, tolerance) for x, y in zip(targets_a, targets_b))
    )


def _is_direct_match(
    a: dict[str, Any],
    b: dict[str, Any],
    levels_a: tuple[Any, ...],
    levels_b: tuple[Any, ...],
) -> bool:
    if a.get("published_at") is None or b.get("published_at") is None:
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

    Rules:
    - same channel: same symbol, side, entry type and level counts; levels within
      1% and posted within 1 hour;
    - cross channel: same setup with levels within 1% and posted within 24 hours.
    The earliest posted signal in each connected group is kept as canonical.
    """
    rows = sorted(rows, key=_sort_key)
    levels = {int(row["id"]): _levels(row) for row in rows}
    parent = list(range(len(rows)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(a: int, b: int) -> None:
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a

    buckets: dict[tuple[str, str, str], list[int]] = {}
    for index, row in enumerate(rows):
        if row.get("published_at") is None:
            continue
        key = (str(row["symbol"]), str(row["side"]), str(row["entry_type"]))
        buckets.setdefault(key, []).append(index)

    for indices in buckets.values():
        # rows are already sorted by published_at, message_id and id
        for left, left_index in enumerate(indices):
            a = rows[left_index]
            for right in range(left + 1, len(indices)):
                b = rows[indices[right]]
                dt = b["published_at"] - a["published_at"]
                if dt > CROSS_CHANNEL_WINDOW:
                    break
                if _is_direct_match(a, b, levels[int(a["id"])], levels[int(b["id"])]):
                    union(left_index, indices[right])

    components: dict[int, list[dict[str, Any]]] = {}
    for index, row in enumerate(rows):
        components.setdefault(find(index), []).append(row)

    duplicates: dict[int, tuple[int, str]] = {}
    groups = 0
    for members in components.values():
        if len(members) < 2:
            continue
        groups += 1
        canonical = min(members, key=_sort_key)
        canonical_levels = levels[int(canonical["id"])]
        for member in members:
            if member["id"] == canonical["id"]:
                continue
            member_levels = levels[int(member["id"])]
            if _is_direct_match(canonical, member, canonical_levels, member_levels):
                exact = member_levels == canonical_levels
                same_channel = int(member["channel_id"]) == int(canonical["channel_id"])
                scope = "same_channel" if same_channel else "cross_channel"
                kind = "exact" if exact else "near"
                reason = f"{scope}_{kind}_copy"
            else:
                reason = "copy_group"
            duplicates[int(member["id"])] = (int(canonical["id"]), reason)

    stats = DedupeStats(scanned=len(rows), groups=groups, duplicates=len(duplicates))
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


def refresh_signal_duplicates(db: Any, *, kind: str) -> DedupeStats | None:
    """Refresh duplicate marks when the DB object supports it (skip test fakes)."""
    if hasattr(db, "list_signals_for_dedupe") and hasattr(db, "apply_signal_duplicates"):
        return dedupe_signals(db, kind=kind, apply=True)
    return None
