"""Isolated-schema integration tests for archive consolidation migration."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from src.config import Settings
from src.database.migration import (
    MigrationVerificationError,
    apply_consolidation,
    build_plan,
)
from src.database.postgres import Database


def _setup():
    import psycopg

    try:
        dsn = Settings.from_env().require_database_url()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"PostgreSQL test database not configured: {exc}")
    suffix = uuid.uuid4().hex[:10]
    target = f"test_mig_t_{suffix}"
    archive = f"test_mig_a_{suffix}"
    try:
        admin = psycopg.connect(dsn, autocommit=True)
        admin.execute(f"CREATE SCHEMA {target}")
        admin.execute(f"CREATE SCHEMA {archive}")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"PostgreSQL not available for migration tests: {exc}")
    db = Database(dsn)
    db.connect()
    db.conn.execute(f"SET search_path TO {target}")
    db.ensure_schema()
    t0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    with psycopg.connect(dsn) as conn:
        conn.execute(f"SET search_path TO {target}")
        cur = conn.cursor()
        cur.execute(f"CREATE TABLE {archive}.messages (channel_id bigint, message_id bigint, text text, published_at timestamptz, edited_at timestamptz, archived_at timestamptz not null, is_forwarded boolean not null default false, primary key(channel_id,message_id))")
        cur.execute(f"CREATE TABLE {archive}.signals (id bigserial primary key, channel_id bigint, message_id bigint, symbol text, side text, entry_type text, entries jsonb default '[]', entry_note text, stop_loss double precision, stop_note text, extra_stops jsonb default '[]', targets jsonb default '[]', target_note text, leverage text, confidence double precision, warnings jsonb default '[]', source_text text, published_at timestamptz, parser_version text, extracted_at timestamptz default now(), unique(channel_id,message_id))")
        cur.execute(f"CREATE TABLE {archive}.sync_state (channel_id bigint primary key, total_collected bigint, oldest_collected_id bigint, newest_collected_id bigint, status text, completed_at timestamptz)")
        cur.execute("INSERT INTO recovery_state (channel_id, live_started_at) VALUES (1, %s)", (t0,))
        cur.execute("INSERT INTO sources (channel_id, username, title) VALUES (1, 'chan1', 'Chan 1')")
        msgs = [
            (1, 101, "same", t0 - timedelta(hours=5), None, t0 - timedelta(days=1), False),
            (1, 102, "pre two", t0 - timedelta(hours=4), None, t0 - timedelta(days=1), False),
            (1, 103, "fwd pre", t0 - timedelta(hours=3), None, t0 - timedelta(days=1), True),
            (1, 104, "archive old text", t0 - timedelta(hours=2), t0 - timedelta(hours=1), t0 - timedelta(days=1), False),
            (1, 105, "pre from live", t0 - timedelta(hours=1), None, t0 - timedelta(days=1), False),
            (1, 106, "post recovered", t0 + timedelta(minutes=10), None, t0 + timedelta(hours=2), False),
            (1, 107, "post live", t0 + timedelta(minutes=20), None, t0 + timedelta(hours=2), False),
            (1, 108, "post fwd", t0 + timedelta(minutes=30), None, t0 + timedelta(hours=2), True),
        ]
        cur.executemany(
            f"INSERT INTO {archive}.messages (channel_id,message_id,text,published_at,edited_at,archived_at,is_forwarded) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            msgs,
        )
        cur.execute(f"INSERT INTO {archive}.sync_state VALUES (1, 8, 101, 108, 'complete', now())")

        def sig(mid, text, pub):
            return (1, mid, "BTC", "LONG", "LIMIT", "[100]", None, 90.0, None, "[]",
                    '[{"value":110.0,"unit":"price"}]', None, None, 1.0, "[]", text, pub, "8")

        cur.executemany(
            f"""INSERT INTO {archive}.signals
                (channel_id,message_id,symbol,side,entry_type,entries,entry_note,stop_loss,stop_note,
                 extra_stops,targets,target_note,leverage,confidence,warnings,source_text,published_at,parser_version)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            [
                sig(102, "pre two", t0 - timedelta(hours=4)),
                sig(104, "archive old text", t0 - timedelta(hours=2)),
                sig(106, "post recovered", t0 + timedelta(minutes=10)),
                sig(107, "post live", t0 + timedelta(minutes=20)),
            ],
        )
        cur.execute(
            "INSERT INTO history_messages (channel_id,message_id,text,published_at,received_at,edited_at,origin,is_forwarded) VALUES (1,101,'same',%s,%s,NULL,'backfill',false)",
            (t0 - timedelta(hours=5), t0 - timedelta(days=2)),
        )
        cur.execute(
            "INSERT INTO history_messages (channel_id,message_id,text,published_at,received_at,edited_at,origin,is_forwarded) VALUES (1,104,'history original',%s,%s,NULL,'backfill',false)",
            (t0 - timedelta(hours=2), t0 - timedelta(days=2)),
        )
        cur.execute(
            "INSERT INTO history_messages (channel_id,message_id,text,published_at,received_at,edited_at,origin,is_forwarded) VALUES (1,100,'legacy only',%s,%s,NULL,'backfill',false)",
            (t0 - timedelta(hours=6), t0 - timedelta(days=2)),
        )
        cur.execute(
            """INSERT INTO history_signals (channel_id,message_id,symbol,side,entry_type,entries,stop_loss,targets,
               confidence,warnings,source_text,published_at,parser_version)
               VALUES (1,104,'BTC','LONG','LIMIT','[100]',90.0,'[{"value":110.0,"unit":"price"}]',1.0,'[]','history original',%s,'8')""",
            (t0 - timedelta(hours=2),),
        )
        cur.execute(
            "INSERT INTO live_messages (channel_id,message_id,text,published_at,received_at,edited_at,is_forwarded,origin) VALUES (1,105,'live old text',%s,%s,NULL,false,'live_event')",
            (t0 - timedelta(hours=1), t0 - timedelta(minutes=30)),
        )
        cur.execute(
            "INSERT INTO live_messages (channel_id,message_id,text,published_at,received_at,edited_at,is_forwarded,origin) VALUES (1,107,'live edited text',%s,%s,%s,false,'live_event')",
            (t0 + timedelta(minutes=20), t0 + timedelta(minutes=21), t0 + timedelta(minutes=25)),
        )
        cur.execute(
            "INSERT INTO live_messages (channel_id,message_id,text,published_at,received_at,edited_at,is_forwarded,origin) VALUES (1,109,'live only',%s,%s,NULL,false,'live_event')",
            (t0 + timedelta(minutes=40), t0 + timedelta(minutes=41)),
        )
        cur.execute(
            """INSERT INTO live_signals (channel_id,message_id,symbol,side,entry_type,entries,stop_loss,targets,
               confidence,warnings,source_text,published_at,parser_version)
               VALUES (1,105,'BTC','LONG','LIMIT','[100]',90.0,'[{"value":110.0,"unit":"price"}]',1.0,'[]','live old text',%s,'8')""",
            (t0 - timedelta(hours=1),),
        )
        cur.execute(
            """INSERT INTO live_signals (channel_id,message_id,symbol,side,entry_type,entries,stop_loss,targets,
               confidence,warnings,source_text,published_at,parser_version)
               VALUES (1,107,'BTC','LONG','LIMIT','[101]',91.0,'[{"value":111.0,"unit":"price"}]',1.0,'[]','live edited text',%s,'8')""",
            (t0 + timedelta(minutes=20),),
        )
        cur.execute(
            """INSERT INTO live_signals (channel_id,message_id,symbol,side,entry_type,entries,stop_loss,targets,
               confidence,warnings,source_text,published_at,parser_version)
               VALUES (1,109,'BTC','LONG','LIMIT','[102]',92.0,'[{"value":112.0,"unit":"price"}]',1.0,'[]','live only',%s,'8')""",
            (t0 + timedelta(minutes=40),),
        )
        conn.commit()
    try:
        yield dsn, target, archive, db
    finally:
        db.close()
        try:
            admin.execute(f"DROP SCHEMA IF EXISTS {target} CASCADE")
            admin.execute(f"DROP SCHEMA IF EXISTS {archive} CASCADE")
        finally:
            admin.close()


def test_dry_run_reports_without_writing_and_apply_consolidates_archive():
    import psycopg

    gen = _setup()
    dsn, target, archive, db = next(gen)
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute(f"SET search_path TO {target}")
            plan = build_plan(conn, archive)
            assert plan.verified_channels == 1 and plan.verification_errors == []
            assert plan.history_messages_to_insert == 3
            assert plan.live_messages_to_insert == 2
            assert plan.live_messages_preboundary_to_move == 1
            assert plan.live_signals_preboundary_to_move == 1
            assert plan.history_signals_to_insert == 1
            assert plan.live_signals_to_insert == 1
            assert plan.conflicts_history_rows == 1
            assert plan.conflicts_live_rows == 2
            assert plan.conflict_fields == 5
            # dry-run wrote nothing: target tables unchanged
            assert conn.execute("SELECT count(*) FROM history_messages").fetchone()[0] == 3
            assert conn.execute("SELECT count(*) FROM live_messages").fetchone()[0] == 3
            conn.rollback()
            conn.execute(f"SET search_path TO {target}")

            report = apply_consolidation(conn, archive)
            conn.commit()
            assert report.applied is True and report.orphan_signals == 0
            cur = conn.cursor()
            assert cur.execute(
                "SELECT message_id, text, origin, is_forwarded FROM history_messages ORDER BY message_id"
            ).fetchall() == [
                (100, "legacy only", "backfill", False),
                (101, "same", "backfill", False),
                (102, "pre two", "archive_full", False),
                (103, "fwd pre", "archive_full", True),
                (104, "history original", "backfill", False),
                (105, "pre from live", "archive_full", False),
            ]
            assert cur.execute(
                "SELECT message_id, text, origin, is_forwarded FROM live_messages ORDER BY message_id"
            ).fetchall() == [
                (106, "post recovered", "archive_recovered", False),
                (107, "live edited text", "live_event", False),
                (108, "post fwd", "archive_recovered", True),
                (109, "live only", "live_event", False),
            ]
            assert cur.execute(
                "SELECT message_id, parser_version FROM history_signals ORDER BY message_id"
            ).fetchall() == [(102, "8"), (104, "8"), (105, "8")]
            live_sig = cur.execute(
                "SELECT message_id, signal_origin, signal_available_at IS NOT NULL FROM live_signals ORDER BY message_id"
            ).fetchall()
            assert live_sig == [(106, "archive_recovered", True), (107, "live_observation", False), (109, "live_observation", False)]
            conflicts = cur.execute(
                "SELECT dataset, message_id, field FROM archive_migration_conflicts ORDER BY dataset, message_id, field"
            ).fetchall()
            assert ("history", 104, "text") in conflicts
            assert ("live", 107, "text") in conflicts
            assert ("live", 105, "text") in conflicts
            moved = cur.execute("SELECT message_id, text FROM archive_migration_moved_live").fetchall()
            assert moved == [(105, "live old text")]
            sync = cur.execute(
                "SELECT channel_id, oldest_collected_id, newest_collected_id, total_collected, status FROM history_sync_state"
            ).fetchall()
            assert sync == [(1, 100, 105, 6, "complete")]
            assert cur.execute("SELECT count(*) FROM archive_migration_verification WHERE verified_at IS NOT NULL").fetchone()[0] == 1

            # idempotent rerun
            report2 = apply_consolidation(conn, archive)
            conn.commit()
            assert (report2.history_messages_after, report2.live_messages_after,
                    report2.history_signals_after, report2.live_signals_after) == (6, 4, 3, 3)

            # tampered/unverified archive is rejected without changes
            conn.execute(f"UPDATE {archive}.sync_state SET total_collected=99 WHERE channel_id=1")
            conn.commit()
            with pytest.raises(MigrationVerificationError):
                apply_consolidation(conn, archive)
            conn.rollback()
    finally:
        try:
            next(gen)
        except StopIteration:
            pass
