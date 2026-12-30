"""Offline tests for duplicate signal detection rules."""
from datetime import datetime, timedelta, timezone

import pytest

from src.extraction.dedupe import (
    DedupeStats,
    dedupe_signals,
    find_duplicates,
)

T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def make_row(
    row_id,
    *,
    channel_id=10,
    message_id=None,
    offset_seconds=0,
    symbol="SOL",
    side="LONG",
    entry_type="LIMIT",
    entries=(100.0,),
    stop_loss=90.0,
    targets=(110.0, 120.0),
    quote_asset=None,
    market_type=None,
):
    return {
        "id": row_id,
        "channel_id": channel_id,
        "message_id": message_id if message_id is not None else row_id,
        "published_at": T0 + timedelta(seconds=offset_seconds),
        "symbol": symbol,
        "side": side,
        "entry_type": entry_type,
        "entries": list(entries),
        "stop_loss": stop_loss,
        "targets": [{"value": value, "unit": "price"} for value in targets],
        "quote_asset": quote_asset,
        "market_type": market_type,
    }


def test_same_channel_exact_copies_keep_earliest():
    rows = [
        make_row(1, offset_seconds=0),
        make_row(2, offset_seconds=10),
        make_row(3, offset_seconds=20),
    ]
    duplicates, stats = find_duplicates(rows)
    assert duplicates == {
        2: (1, "same_channel_exact_duplicate"),
        3: (1, "same_channel_exact_duplicate"),
    }
    assert stats == DedupeStats(scanned=3, groups=1, duplicates=2)


def test_same_channel_near_spot_futures_copy():
    rows = [
        make_row(1, offset_seconds=0, entries=(0.005798,), stop_loss=0.005564, targets=(0.005915,)),
        make_row(2, offset_seconds=21, entries=(0.00581,), stop_loss=0.00556, targets=(0.00593,)),
    ]
    duplicates, stats = find_duplicates(rows)
    assert duplicates == {2: (1, "same_channel_near_similarity")}
    assert stats.groups == 1 and stats.duplicates == 1


def test_same_channel_requires_close_levels():
    rows = [
        make_row(1, entries=(100.0,), stop_loss=90.0, targets=(110.0, 120.0)),
        make_row(2, offset_seconds=30, entries=(102.0,), stop_loss=90.0, targets=(110.0, 120.0)),
    ]
    duplicates, stats = find_duplicates(rows)
    assert duplicates == {}
    assert stats.groups == 0 and stats.duplicates == 0


def test_same_channel_requires_time_window():
    rows = [
        make_row(1, offset_seconds=0),
        make_row(2, offset_seconds=2 * 60 * 60),
    ]
    duplicates, _ = find_duplicates(rows)
    assert duplicates == {}


def test_cross_channel_copy_keeps_earliest_posted():
    rows = [
        make_row(5, channel_id=20, offset_seconds=3600, message_id=5),
        make_row(1, channel_id=10, offset_seconds=0, message_id=1),
    ]
    duplicates, stats = find_duplicates(rows)
    assert duplicates == {5: (1, "cross_channel_exact_duplicate")}
    assert stats.groups == 1 and stats.duplicates == 1


def test_cross_channel_requires_24_hour_window():
    rows = [
        make_row(1, channel_id=10, offset_seconds=0),
        make_row(2, channel_id=20, offset_seconds=25 * 60 * 60),
    ]
    duplicates, _ = find_duplicates(rows)
    assert duplicates == {}


def test_transitive_chain_does_not_group_rows_outside_direct_match():
    rows = [
        make_row(1, channel_id=10, offset_seconds=0),
        make_row(2, channel_id=20, offset_seconds=50 * 60),
        make_row(3, channel_id=10, offset_seconds=100 * 60),
    ]
    duplicates, stats = find_duplicates(rows)
    assert duplicates == {2: (1, "cross_channel_exact_duplicate")}
    assert stats.groups == 1 and stats.duplicates == 1


def test_different_quote_or_market_type_is_not_duplicate():
    rows = [
        make_row(1, offset_seconds=0, quote_asset="USD"),
        make_row(2, offset_seconds=5, quote_asset="USDT"),
        make_row(3, offset_seconds=10, quote_asset="USDT", market_type="SPOT"),
        make_row(4, offset_seconds=15, quote_asset="USDT", market_type="PERPETUAL"),
    ]
    duplicates, stats = find_duplicates(rows)
    assert duplicates == {}
    assert stats.duplicates == 0


def test_price_and_percent_targets_with_same_number_are_not_duplicate():
    def row(row_id, target):
        base = make_row(row_id, offset_seconds=row_id)
        base["targets"] = [target]
        return base

    rows = [
        row(1, {"value": 110.0, "unit": "price"}),
        row(2, {"value": 110.0, "unit": "percent"}),
        row(3, {"value": 110.0, "unit": "price"}),
    ]
    duplicates, _ = find_duplicates(rows)
    assert duplicates == {3: (1, "same_channel_exact_duplicate")}


def test_extra_stops_and_target_units_are_part_of_semantics():
    a = make_row(1, offset_seconds=0)
    a["extra_stops"] = [85.0]
    b = make_row(2, offset_seconds=5)
    b["extra_stops"] = []
    c = make_row(3, offset_seconds=10)
    c["extra_stops"] = [85.0]
    c["targets"] = [{"value": 110.0, "unit": "percent"}]
    duplicates, _ = find_duplicates([a, b, c])
    assert duplicates == {}


def test_different_symbol_side_type_or_level_shape_not_duplicate():
    rows = [
        make_row(1, offset_seconds=0),
        make_row(2, offset_seconds=5, symbol="BTC"),
        make_row(3, offset_seconds=10, side="SHORT"),
        make_row(4, offset_seconds=15, entry_type="ZONE"),
        make_row(5, offset_seconds=20, targets=(110.0,)),
        make_row(6, offset_seconds=25, entries=(100.0, 101.0)),
    ]
    duplicates, stats = find_duplicates(rows)
    assert duplicates == {}
    assert stats.groups == 0


class FakeDedupeDB:
    def __init__(self, rows):
        self.rows = rows
        self.applied = None

    def list_signals_for_dedupe(self, kind):
        return self.rows

    def apply_signal_duplicates(self, kind, duplicates):
        self.applied = (kind, duplicates)
        return len(duplicates)


def test_dedupe_signals_can_dry_run_and_apply():
    db = FakeDedupeDB([make_row(1), make_row(2, offset_seconds=5)])
    dry = dedupe_signals(db, kind="history", apply=False)
    assert dry.duplicates == 1 and db.applied is None
    applied = dedupe_signals(db, kind="history", apply=True)
    assert applied.duplicates == 1
    assert db.applied == ("history", {2: (1, "same_channel_exact_duplicate")})


def test_dedupe_signals_rejects_unknown_kind():
    with pytest.raises(ValueError):
        dedupe_signals(FakeDedupeDB([]), kind="other")


def test_explicit_repeat_opportunity_is_not_collapsed_into_previous_post():
    first = make_row(1, offset_seconds=0)
    repeat = make_row(2, offset_seconds=1800)
    repeat["explicit_repeat"] = True
    duplicates, stats = find_duplicates([first, repeat])
    assert duplicates == {}
    assert stats.duplicates == 0

    copy_after_repeat = make_row(3, offset_seconds=1860)
    duplicates, _ = find_duplicates([first, repeat, copy_after_repeat])
    assert duplicates == {3: (1, "same_channel_exact_duplicate")}
