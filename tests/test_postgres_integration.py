"""PostgreSQL integration tests against isolated temporary schemas.

These tests never touch the real public/history_archive data. They are skipped
when the local PostgreSQL instance from .env is unavailable.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from src.config import Settings
from src.database.postgres import Database
from src.extraction.pipeline import (
    PARSER_VERSION,
    extract_history_signals,
    extract_live_signals,
    store_live_signal,
)


def _dsn() -> str:
    try:
        return Settings.from_env().require_database_url()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"PostgreSQL test database not configured: {exc}")


@pytest.fixture
def schema_conn():
    import psycopg

    dsn = _dsn()
    schema = f"test_sc_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(dsn, autocommit=True)
        admin.execute(f"CREATE SCHEMA {schema}")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"PostgreSQL not available for tests: {exc}")
    try:
        db = Database(dsn)
        db.connect()
        db.conn.execute(f"SET search_path TO {schema}")
        db.ensure_schema()
        db.commit()
        yield dsn, schema
        db.close()
    finally:
        try:
            admin.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        finally:
            admin.close()


def _open(dsn: str, schema: str) -> Database:
    db = Database(dsn)
    db.connect()
    db.conn.execute(f"SET search_path TO {schema}")
    return db


def test_versioned_history_extraction_dry_run_and_apply(schema_conn):
    dsn, schema = schema_conn
    db = _open(dsn, schema)
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    try:
        with db.conn.cursor() as cur:
            rows = [
                (10, 1, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", t0, t0, None, "backfill", False),
                (10, 2, "BTC/USDT LONG\nEntry: if breakout 100\nSL: 90\nTP: 120", t0, t0, None, "backfill", False),
                (10, 3, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", t0, t0, None, "backfill", True),
            ]
            cur.executemany(
                """INSERT INTO history_messages
                   (channel_id, message_id, text, published_at, received_at, edited_at, origin, is_forwarded)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                rows,
            )
        db.commit()
        first = extract_history_signals(db, batch_size=1)
        db.commit()
        assert first.scanned == 2 and first.newly_accepted == 1 and first.inserted == 1
        assert first.incomplete == 1
        with db.conn.cursor() as cur:
            cur.execute("SELECT symbol, quote_asset, asset_class, parser_version, signal_available_at FROM history_signals")
            sig = cur.fetchone()
            assert sig == ("BTC", "USDT", "CRYPTO", PARSER_VERSION, t0)
            cur.execute("SELECT message_id, parser_version, parse_status FROM history_messages ORDER BY message_id")
            meta = cur.fetchall()
            assert meta[0] == (1, PARSER_VERSION, "SIGNAL")
            assert meta[1] == (2, PARSER_VERSION, "INCOMPLETE")
            assert meta[2] == (3, None, None)  # forwarded raw is kept, never parsed as a signal
        assert extract_history_signals(db).scanned == 0

        # Simulate an older parser version with a wrong accepted signal, a missing
        # signal and a signal that the current parser rejects.
        with db.conn.cursor() as cur:
            cur.execute("UPDATE history_messages SET parser_version='old' WHERE message_id=1")
            cur.execute(
                """UPDATE history_signals SET symbol='WRONG', quote_asset='USD', parser_version='old'
                   WHERE message_id=1"""
            )
            cur.execute(
                """INSERT INTO history_messages
                   (channel_id, message_id, text, published_at, received_at, origin, is_forwarded, parser_version)
                   VALUES (10, 4, 'ETH/USDT SPOT LONG\nEntry: 2000\nSL: 1900\nTP: 2200', %s, %s, 'backfill', false, 'old')""",
                (t0, t0),
            )
            cur.execute(
                """INSERT INTO history_messages
                   (channel_id, message_id, text, published_at, received_at, origin, is_forwarded, parser_version)
                   VALUES (10, 5, 'BTC/USDT SHORT\nEntry: 100\nSL: 90\nTP: 110', %s, %s, 'backfill', false, 'old')""",
                (t0, t0),
            )
            cur.execute(
                """INSERT INTO history_signals
                   (channel_id, message_id, symbol, side, entry_type, entries, stop_loss, targets,
                    confidence, warnings, source_text, published_at, parser_version)
                   VALUES (10, 5, 'BTC', 'SHORT', 'LIMIT', '[100]', 90, '[{\"value\":110,\"unit\":\"price\"}]',
                           1.0, '[]', 'BTC/USDT SHORT', %s, 'old')""",
                (t0,),
            )
        db.commit()

        dry = extract_history_signals(db, dry_run=True, batch_size=1)
        assert (dry.scanned, dry.updated, dry.newly_accepted, dry.newly_rejected) == (3, 1, 1, 1)
        with db.conn.cursor() as cur:
            cur.execute("SELECT symbol FROM history_signals WHERE message_id=1")
            assert cur.fetchone()[0] == "WRONG"  # dry-run wrote nothing
            cur.execute("SELECT count(*) FROM history_signals WHERE message_id=5")
            assert cur.fetchone()[0] == 1

        applied = extract_history_signals(db, batch_size=1)
        db.commit()
        assert (applied.scanned, applied.updated, applied.newly_accepted, applied.newly_rejected) == (3, 1, 1, 1)
        with db.conn.cursor() as cur:
            cur.execute("SELECT message_id, symbol, quote_asset, market_type, parser_version FROM history_signals ORDER BY message_id")
            assert cur.fetchall() == [
                (1, "BTC", "USDT", None, PARSER_VERSION),
                (4, "ETH", "USDT", "SPOT", PARSER_VERSION),
            ]
            cur.execute("SELECT text FROM history_messages WHERE message_id=5")
            assert cur.fetchone()[0].startswith("BTC/USDT SHORT")  # raw message stays intact
    finally:
        db.close()


def test_versioned_live_extraction_preserves_original_observation(schema_conn):
    dsn, schema = schema_conn
    db = _open(dsn, schema)
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    try:
        with db.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO live_messages
                   (channel_id, message_id, text, published_at, received_at, is_forwarded, origin)
                   VALUES (10, %s, %s, %s, %s, false, 'live_event')""",
                [
                    (1, "ETH/USDT LONG\nEntry: 2000\nSL: 1900\nTP: 2200", t0, t0),
                    (2, "SOL/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", t0, t0),
                    (3, "BTC/USDT SHORT\nEntry: 100\nSL: 90\nTP: 110", t0, t0),
                ],
            )
            cur.execute("UPDATE live_messages SET parser_version='old'")
            # Original v8 live observations: one valid (without new instrument fields),
            # one missing signal, one contradictory signal accepted by the old parser.
            cur.execute(
                """INSERT INTO live_signals
                   (channel_id, message_id, symbol, side, entry_type, entries, stop_loss, targets,
                    confidence, warnings, source_text, published_at, parser_version, signal_origin)
                   VALUES (10, 1, 'ETH', 'LONG', 'LIMIT', '[2000]', 1900,
                           '[{\"value\":2200,\"unit\":\"price\"}]', 1.0, '[]',
                           'ETH/USDT LONG\nEntry: 2000\nSL: 1900\nTP: 2200', %s, '8', 'live_observation')""",
                (t0,),
            )
            cur.execute(
                """INSERT INTO live_signals
                   (channel_id, message_id, symbol, side, entry_type, entries, stop_loss, targets,
                    confidence, warnings, source_text, published_at, parser_version, signal_origin)
                   VALUES (10, 3, 'BTC', 'SHORT', 'LIMIT', '[100]', 90,
                           '[{\"value\":110,\"unit\":\"price\"}]', 1.0, '[]',
                           'BTC/USDT SHORT\nEntry: 100\nSL: 90\nTP: 110', %s, '8', 'live_observation')""",
                (t0,),
            )
        db.commit()
        stats = extract_live_signals(db)
        db.commit()
        assert (stats.scanned, stats.updated, stats.newly_accepted, stats.newly_rejected) == (3, 1, 1, 1)
        with db.conn.cursor() as cur:
            cur.execute(
                """SELECT symbol, quote_asset, parser_version, signal_origin, reparsed_status,
                          reparsed_signal->>'symbol', reparsed_parser_version, signal_available_at
                   FROM live_signals WHERE message_id=1"""
            )
            row = cur.fetchone()
            assert row[0] == "ETH" and row[1] is None and row[2] == "8"
            assert row[3] == "live_observation"
            assert row[4] == "SIGNAL" and row[5] == "ETH"
            assert row[6] == PARSER_VERSION
            assert row[7] is None  # original v8 observation fields are not rewritten
            cur.execute(
                "SELECT reparsed_signal->>'signal_available_at' FROM live_signals WHERE message_id=1"
            )
            assert cur.fetchone()[0] is not None
            cur.execute(
                """SELECT symbol, signal_origin, parser_version, signal_available_at
                   FROM live_signals WHERE message_id=2"""
            )
            new = cur.fetchone()
            assert new[0] == "SOL" and new[1] == "reparsed" and new[2] == PARSER_VERSION
            assert new[3] is not None
            cur.execute(
                """SELECT symbol, parser_version, reparsed_status, reparsed_signal
                   FROM live_signals WHERE message_id=3"""
            )
            rejected = cur.fetchone()
            assert rejected[0] == "BTC" and rejected[1] == "8"
            assert rejected[2] == "INCOMPLETE" and rejected[3] is None
            cur.execute("SELECT text FROM live_messages WHERE message_id=1")
            assert cur.fetchone()[0].startswith("ETH/USDT LONG")
    finally:
        db.close()


def test_incremental_live_dedupe_respects_instrument_and_target_units(schema_conn):
    dsn, schema = schema_conn
    db = _open(dsn, schema)
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    try:
        with db.conn.cursor() as cur:
            cur.execute("INSERT INTO sources (channel_id, username) VALUES (10, 'chan')")

        def add(mid, text, minutes):
            now = t0 + timedelta(minutes=minutes)
            with db.conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO live_messages
                       (channel_id, message_id, text, published_at, received_at, is_forwarded, origin)
                       VALUES (10, %s, %s, %s, %s, false, 'live_event')""",
                    (mid, text, now, now),
                )
            assert store_live_signal(db, 10, mid, text, now, available_at=now) is True
            db.commit()

        add(1, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", 0)
        add(2, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", 10)
        add(3, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", 20)
        add(4, "BTC/USD LONG\nEntry: 100\nSL: 90\nTP: 120", 30)
        add(5, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 10%", 40)
        with db.conn.cursor() as cur:
            cur.execute(
                """SELECT message_id, duplicate_of, duplicate_reason FROM live_signals
                   WHERE message_id IN (1,2,3,4,5) ORDER BY message_id"""
            )
            rows = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        with db.conn.cursor() as cur:
            cur.execute("SELECT id FROM live_signals WHERE message_id=1")
            first_id = cur.fetchone()[0]
        assert rows[2] == (first_id, "same_channel_exact_duplicate")
        assert rows[3] == (first_id, "same_channel_exact_duplicate")
        assert rows[4] == (None, None)
        assert rows[5] == (None, None)
    finally:
        db.close()

def test_full_history_collection_real_db_resumable_and_extractable(schema_conn):
    import asyncio
    from dataclasses import replace
    from types import SimpleNamespace

    from src.collectors.history import collect_history
    from src.config import Settings

    dsn, schema = schema_conn
    db = _open(dsn, schema)
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

    class Client:
        def __init__(self, messages):
            self.messages = messages
            self.calls = []

        async def get_entity(self, source):
            return SimpleNamespace(id=10, username="chan", title="Chan")

        def iter_messages(self, entity, limit=None, offset_id=0):
            self.calls.append((limit, offset_id))
            return self._iter(limit, offset_id)

        async def _iter(self, limit, offset_id):
            items = [m for m in self.messages if m.id < offset_id] if offset_id else list(self.messages)
            for i, msg in enumerate(items):
                if limit is not None and i >= limit:
                    return
                yield msg

    def msg(mid, text, *, forwarded=False):
        return SimpleNamespace(
            id=mid, text=text, raw_text=text,
            date=t0 - timedelta(hours=mid),
            edit_date=None,
            fwd_from=object() if forwarded else None,
        )

    messages = [
        msg(5, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120"),
        msg(4, "forwarded signal\nEntry: 100\nSL: 90\nTP: 120", forwarded=True),
        msg(3, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120"),
        msg(2, "live period 2"),
        msg(1, "live period 1"),
    ]
    settings = replace(
        Settings.from_env(environ={"TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": "x"}),
        collect_batch_size=2, probe_delay_seconds=0.0,
    )
    try:
        db.ensure_live_started(10, t0 - timedelta(hours=2.5))
        db.commit()
        client = Client(messages)
        result = asyncio.run(collect_history(client, db, "@chan", limit=None, full=True, settings=settings))
        assert result.status == "complete" and result.complete is True
        assert (result.fetched, result.inserted, result.skipped_forwarded, result.skipped_live) == (5, 3, 1, 2)
        assert result.oldest_stored_id == 3 and result.newest_stored_id == 5 and result.total_in_db == 3
        with db.conn.cursor() as cur:
            cur.execute("SELECT message_id, is_forwarded, origin FROM history_messages ORDER BY message_id")
            assert cur.fetchall() == [(3, False, "backfill"), (4, True, "backfill"), (5, False, "backfill")]
            cur.execute("SELECT oldest_collected_id, newest_collected_id, total_collected, status FROM history_sync_state WHERE channel_id=10")
            assert cur.fetchone() == (1, 5, 3, "complete")

        stats = extract_history_signals(db)
        db.commit()
        assert stats.scanned == 2 and stats.newly_accepted == 2 and stats.incomplete == 0
        with db.conn.cursor() as cur:
            cur.execute("SELECT message_id FROM history_signals ORDER BY message_id")
            assert cur.fetchall() == [(3,), (5,)]
            cur.execute("SELECT message_id, parser_version, parse_status FROM history_messages ORDER BY message_id")
            assert cur.fetchall() == [(3, PARSER_VERSION, "SIGNAL"), (4, None, None), (5, PARSER_VERSION, "SIGNAL")]

        client2 = Client(messages)
        again = asyncio.run(collect_history(client2, db, "@chan", limit=None, full=True, settings=settings))
        assert again.status == "already_complete" and again.fetched == 0
        assert client2.calls == []
        assert extract_history_signals(db).scanned == 0
    finally:
        db.close()


def test_unique_live_signals_view_returns_effective_accepted_signals(schema_conn):
    dsn, schema = schema_conn
    db = _open(dsn, schema)
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    try:
        with db.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO live_messages
                   (channel_id, message_id, text, published_at, received_at,
                    is_forwarded, origin, deleted_at)
                   VALUES (10, %s, %s, %s, %s, false, 'live_observed', %s)""",
                [
                    (1, "BTC/USDT LONG on Binance\nEntry: 100\nSL: 90\nTP: 120", t0, t0, None),
                    (2, "ETH/USDT LONG\nEntry: if breakout 100\nSL: 90\nTP: 120", t0, t0, None),
                    (3, "SOL/USDT LONG\nEntry: 10\nSL: 9\nTP: 12", t0, t0, t0),
                ],
            )
            old_signal_sql = """INSERT INTO live_signals
                (channel_id, message_id, symbol, side, entry_type, entries, stop_loss,
                 targets, confidence, warnings, source_text, published_at, parser_version,
                 signal_origin, deleted_at)
                VALUES (10, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, 1.0, '[]'::jsonb,
                        %s, %s, '8', 'live_observation', %s)"""
            cur.execute(old_signal_sql, (
                1, "WRONG", "SHORT", "STAGED", "[1]", 2.0, '[{"value": 3, "unit": "price"}]',
                "BTC/USDT LONG on Binance\nEntry: 100\nSL: 90\nTP: 120", t0, None,
            ))
            cur.execute(old_signal_sql, (
                2, "ETH", "LONG", "LIMIT", "[100]", 90.0, '[{"value": 120, "unit": "price"}]',
                "ETH/USDT LONG\nEntry: if breakout 100\nSL: 90\nTP: 120", t0, None,
            ))
            cur.execute(old_signal_sql, (
                3, "SOL", "LONG", "LIMIT", "[10]", 9.0, '[{"value": 12, "unit": "price"}]',
                "SOL/USDT LONG\nEntry: 10\nSL: 9\nTP: 12", t0, t0,
            ))
        db.commit()

        stats = extract_live_signals(db)
        db.commit()
        assert stats.scanned == 2
        # Original observation cannot be rewritten by re-extraction; missing
        # original availability is recovered from first-receipt evidence.
        with db.conn.cursor() as cur:
            cur.execute(
                "SELECT symbol, side, entry_type, signal_available_at, reparsed_status "
                "FROM live_signals WHERE message_id=1"
            )
            raw = cur.fetchone()
            assert raw[:3] == ("WRONG", "SHORT", "STAGED")
            assert raw[3] == t0 and raw[4] == "SIGNAL"

        # New rows parsed directly by the current parser (no reparsed payload).
        for mid, text, minutes in (
            (4, "ETH/USDT LONG\nEntry: 100\nSL: 90\nTP: 110", 10),
            (5, "ETH/USDT LONG\nEntry: 100.5\nSL: 90\nTP: 110", 20),
        ):
            at = t0 + timedelta(minutes=minutes)
            with db.conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO live_messages
                       (channel_id, message_id, text, published_at, received_at,
                        is_forwarded, origin)
                       VALUES (10, %s, %s, %s, %s, false, 'live_observed')""",
                    (mid, text, at, at),
                )
            assert store_live_signal(db, 10, mid, text, at, available_at=at) is True
            db.commit()

        with db.conn.cursor() as cur:
            cur.execute(
                """SELECT message_id, symbol, side, entry_type, entries, stop_loss, targets,
                          quote_asset, asset_class, exchange, parser_version, signal_available_at
                   FROM unique_live_signals ORDER BY message_id"""
            )
            rows = cur.fetchall()
            cur.execute("SELECT count(*) FROM unique_live_signals")
            view_count = cur.fetchone()[0]
        assert [r[0] for r in rows] == [1, 4, 5]
        assert view_count == 3
        assert rows[0][1] == "BTC" and rows[0][2] == "LONG" and rows[0][3] == "LIMIT"
        assert rows[0][4] == [100.0] and rows[0][5] == 90.0
        assert [t["value"] for t in rows[0][6]] == [120.0]
        assert rows[0][7] == "USDT" and rows[0][8] == "CRYPTO" and rows[0][9] == "BINANCE"
        assert rows[0][10] == PARSER_VERSION and rows[0][11] > t0  # not backdated
        assert rows[1][1] == "ETH" and rows[2][1] == "ETH"

        # Deduplication reads the effective accepted rows, excludes rejected and
        # deleted rows, and keeps near-similar signals visible.
        effective = db.list_signals_for_dedupe("live")
        by_mid = {int(r["message_id"]): r for r in effective}
        assert set(by_mid) == {1, 4, 5}
        assert by_mid[1]["symbol"] == "BTC" and by_mid[1]["quote_asset"] == "USDT"
        with db.conn.cursor() as cur:
            cur.execute(
                "SELECT duplicate_reason FROM live_signals WHERE message_id=5"
            )
            assert cur.fetchone()[0] == "same_channel_near_similarity"
    finally:
        db.close()


def test_history_extraction_applies_archive_edit_conflict_availability(schema_conn):
    dsn, schema = schema_conn
    db = _open(dsn, schema)
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    try:
        with db.conn.cursor() as cur:
            cur.execute(
                """CREATE TABLE archive_migration_conflicts (
                    dataset TEXT, channel_id BIGINT, message_id BIGINT, field TEXT,
                    existing_value TEXT, archive_value TEXT,
                    detected_at TIMESTAMPTZ NOT NULL DEFAULT now())"""
            )
            cur.executemany(
                """INSERT INTO history_messages
                   (channel_id, message_id, text, published_at, received_at, origin, is_forwarded)
                   VALUES (10, %s, %s, %s, %s, 'backfill', false)""",
                [
                    (1, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", t0, t0),
                    (2, "ETH/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", t0, t0),
                ],
            )
            conflict_time = t0 + timedelta(hours=2)
            cur.execute(
                """INSERT INTO archive_migration_conflicts
                   (dataset, channel_id, message_id, field, existing_value, archive_value)
                   VALUES ('history', 10, 1, 'edited_at', NULL, %s)""",
                (conflict_time.isoformat(),),
            )
        db.commit()
        stats = extract_history_signals(db)
        db.commit()
        assert stats.newly_accepted == 2
        with db.conn.cursor() as cur:
            cur.execute(
                "SELECT message_id, signal_available_at, warnings "
                "FROM history_signals ORDER BY message_id"
            )
            rows = cur.fetchall()
        assert rows[0][1] == conflict_time
        assert "archive_edit_conflict" in rows[0][2]
        assert rows[1][1] == t0 and "archive_edit_conflict" not in rows[1][2]
    finally:
        db.close()


def test_recover_missing_live_availability_uses_existing_evidence(schema_conn):
    dsn, schema = schema_conn
    db = _open(dsn, schema)
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    try:
        with db.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO live_messages
                   (channel_id, message_id, text, published_at, received_at,
                    is_forwarded, origin)
                   VALUES (10, %s, %s, %s, %s, false, %s)""",
                [
                    (1, "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", t0, t0, "live_observed"),
                    (2, "ETH/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", t0 + timedelta(seconds=1), t0, "live_observed"),
                    (3, "SOL/USDT LONG\nEntry: 10\nSL: 9\nTP: 12", t0, t0, "archive_recovered"),
                ],
            )
            signal_sql = """INSERT INTO live_signals
                (channel_id, message_id, symbol, side, entry_type, entries, stop_loss,
                 targets, confidence, warnings, source_text, published_at, parser_version,
                 signal_origin)
                VALUES (10, %s, %s, 'LONG', 'LIMIT', '[100]'::jsonb, 90,
                        '[{"value": 120, "unit": "price"}]'::jsonb, 1.0, '[]'::jsonb,
                        'text', %s, '8', %s)"""
            cur.execute(signal_sql, (1, "BTC", t0, "live_observation"))
            cur.execute(signal_sql, (2, "ETH", t0, "live_observation"))
            cur.execute(signal_sql, (3, "SOL", t0, "archive_recovered"))
            cur.executemany(
                """INSERT INTO live_events
                   (channel_id, message_id, kind, text, published_at, edited_at, recorded_at)
                   VALUES (10, 1, 'edit', 'updated', %s, %s, %s)""",
                [
                    (t0, t0 + timedelta(minutes=10), t0 + timedelta(minutes=10)),
                    (t0, t0 + timedelta(minutes=30), t0 + timedelta(minutes=30)),
                ],
            )
        db.commit()
        updated = db.recover_missing_live_availability()
        db.commit()
        assert updated == 2
        with db.conn.cursor() as cur:
            cur.execute(
                "SELECT message_id, signal_available_at FROM live_signals ORDER BY message_id"
            )
            rows = dict(cur.fetchall())
        assert rows[1] == t0 + timedelta(minutes=30)
        assert rows[2] == t0 + timedelta(seconds=1)
        assert rows[3] is None
    finally:
        db.close()


def test_unresolved_live_text_symbol_conflict_is_excluded_from_effective_view(schema_conn):
    dsn, schema = schema_conn
    db = _open(dsn, schema)
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    conflict_text = (
        "#MAGA      4\ufe0f\u20e3 4\ufe0f\u20e3 5\ufe0f\u20e3\n\n"
        "Entry: 0.47203 - 0.39183\n\nSL: 0.30790\n\nTp: 20.51851"
    )
    archive_text = conflict_text.replace("#MAGA", "#MAGMA")
    normal_text = "BTC/USDT LONG on Binance\nEntry: 100\nSL: 90\nTP: 120"
    try:
        with db.conn.cursor() as cur:
            cur.execute(
                """CREATE TABLE archive_migration_conflicts (
                    dataset TEXT, channel_id BIGINT, message_id BIGINT, field TEXT,
                    existing_value TEXT, archive_value TEXT,
                    detected_at TIMESTAMPTZ NOT NULL DEFAULT now())"""
            )
            cur.executemany(
                """INSERT INTO live_messages
                   (channel_id, message_id, text, published_at, received_at,
                    is_forwarded, origin)
                   VALUES (10, %s, %s, %s, %s, false, 'live_observed')""",
                [
                    (1, conflict_text, t0, t0),
                    (2, normal_text, t0, t0),
                ],
            )
            old_signal_sql = """INSERT INTO live_signals
                (channel_id, message_id, symbol, side, entry_type, entries, stop_loss,
                 targets, confidence, warnings, source_text, published_at, parser_version,
                 signal_origin)
                VALUES (10, %s, %s, 'LONG', 'LIMIT', '[1]'::jsonb, 1,
                        '[{"value": 2, "unit": "price"}]'::jsonb, 1.0, '[]'::jsonb,
                        %s, %s, '8', 'live_observation')"""
            cur.execute(old_signal_sql, (1, "MAGA", conflict_text, t0))
            cur.execute(old_signal_sql, (2, "BTC", normal_text, t0))
            cur.execute(
                """INSERT INTO archive_migration_conflicts
                   (dataset, channel_id, message_id, field, existing_value, archive_value)
                   VALUES ('live', 10, 1, 'text', %s, %s)""",
                (conflict_text, archive_text),
            )
        db.commit()
        stats = extract_live_signals(db)
        db.commit()
        assert stats.signals == 2
        with db.conn.cursor() as cur:
            cur.execute(
                "SELECT message_id, reparsed_status, reparsed_signal->'warnings' "
                "FROM live_signals ORDER BY message_id"
            )
            rows = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
            cur.execute("SELECT message_id FROM unique_live_signals ORDER BY message_id")
            view_ids = [r[0] for r in cur.fetchall()]
        assert rows[1][0] == "SIGNAL"
        assert "unresolved_symbol_conflict" in rows[1][1]
        assert "unresolved_symbol_conflict" not in rows[2][1]
        assert view_ids == [2]
        assert [int(r["message_id"]) for r in db.list_signals_for_dedupe("live")] == [2]
        totals = db.signal_totals()
        assert totals["live_accepted_signals"] == 1
        assert totals["live_excluded_signals"] == 1
        assert totals["canonical_live_signals"] == 1
        assert totals["unique_live_signals"] == 1
    finally:
        db.close()
