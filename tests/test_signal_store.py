"""Tests for storing extracted signals in history and live signal tables."""
from datetime import datetime, timezone

from src.extraction.pipeline import (
    PARSER_VERSION,
    extract_history_signals,
    extract_live_signals,
    store_live_signal,
)

T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
SIGNAL_TEXT = "#SOL/USDT LONG\nEntry: 180\nSL: 168\nTP1: 190\nTP2: 200"
RESULT_TEXT = "#SOL/USDT Take-Profit target 1 ✅ Profit: 5% 📈 Period: 1 hr 20 min ⏰"


class FakeSignalDB:
    def __init__(self):
        self.history_messages = []
        self.live_messages = []
        self.history_signals = {}
        self.live_signals = {}

    def list_unprocessed_history_messages(self, channel_id=None):
        return [m for m in self.history_messages
                if (channel_id is None or m["channel_id"] == channel_id)
                and (m["channel_id"], m["message_id"]) not in self.history_signals]

    def list_unprocessed_live_messages(self, channel_id=None):
        return [m for m in self.live_messages
                if (channel_id is None or m["channel_id"] == channel_id)
                and (m["channel_id"], m["message_id"]) not in self.live_signals]

    def insert_history_signals(self, rows):
        n = 0
        for row in rows:
            key = (row["channel_id"], row["message_id"])
            if key not in self.history_signals:
                self.history_signals[key] = row
                n += 1
        return n

    def insert_live_signals(self, rows):
        n = 0
        for row in rows:
            key = (row["channel_id"], row["message_id"])
            if key not in self.live_signals:
                self.live_signals[key] = row
                n += 1
        return n

    def insert_live_signal(self, row):
        return self.insert_live_signals([row]) == 1


def test_history_extraction_stores_only_complete_signals():
    db = FakeSignalDB()
    db.history_messages = [
        {"channel_id": 10, "message_id": 1, "text": SIGNAL_TEXT, "published_at": T0},
        {"channel_id": 10, "message_id": 2, "text": RESULT_TEXT, "published_at": T0},
        {"channel_id": 10, "message_id": 3, "text": "Market analysis only, no setup.", "published_at": T0},
        {"channel_id": 10, "message_id": 4, "text": "$PEPE LONG ALERT Entry: 0.00001 TP: 0.000012", "published_at": T0},
    ]
    stats = extract_history_signals(db)
    assert (stats.scanned, stats.signals, stats.inserted) == (4, 1, 1)
    assert stats.incomplete == 1 and stats.non_signal == 2
    assert list(db.history_signals) == [(10, 1)]
    row = db.history_signals[(10, 1)]
    assert row["symbol"] == "SOL" and row["side"] == "LONG"
    assert row["entry_type"] == "LIMIT" and row["entries"] == [180.0]
    assert row["stop_loss"] == 168.0
    assert [t["value"] for t in row["targets"]] == [190.0, 200.0]
    assert row["source_text"] == SIGNAL_TEXT
    assert row["parser_version"] == PARSER_VERSION
    assert row["published_at"] == T0

    again = extract_history_signals(db)
    assert again.scanned == 3 and again.signals == 0 and again.inserted == 0


def test_live_extraction_uses_separate_table_and_channel_filter():
    db = FakeSignalDB()
    db.history_messages = [{"channel_id": 10, "message_id": 1, "text": SIGNAL_TEXT, "published_at": T0}]
    db.live_messages = [
        {"channel_id": 10, "message_id": 2, "text": SIGNAL_TEXT, "published_at": T0},
        {"channel_id": 99, "message_id": 3, "text": SIGNAL_TEXT, "published_at": T0},
        {"channel_id": 10, "message_id": 4, "text": RESULT_TEXT, "published_at": T0},
    ]
    extract_history_signals(db)
    stats = extract_live_signals(db, channel_id=10)
    assert stats.scanned == 2 and stats.signals == 1 and stats.inserted == 1
    assert list(db.live_signals) == [(10, 2)]
    assert list(db.history_signals) == [(10, 1)]


def test_store_live_signal_direct_and_ignore_non_signal():
    db = FakeSignalDB()
    assert store_live_signal(db, 7, 50, SIGNAL_TEXT, T0) is True
    assert store_live_signal(db, 7, 50, SIGNAL_TEXT, T0) is False
    assert store_live_signal(db, 7, 51, RESULT_TEXT, T0) is False
    assert list(db.live_signals) == [(7, 50)]
