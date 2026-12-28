"""PostgreSQL persistence layer for Signal Collector (psycopg 3, plain SQL).

Tables: sources, history_messages, history_signals, live_messages, live_signals,
live_events, history_differences, recovery_state and history_sync_state.
No ORM and no migrations tooling yet.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

import psycopg
from psycopg.types.json import Jsonb

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS live_messages (
        channel_id BIGINT NOT NULL, message_id BIGINT NOT NULL, text TEXT,
        published_at TIMESTAMPTZ, received_at TIMESTAMPTZ NOT NULL,
        edited_at TIMESTAMPTZ, PRIMARY KEY (channel_id, message_id))""",
    """CREATE TABLE IF NOT EXISTS history_messages (
        channel_id BIGINT NOT NULL, message_id BIGINT NOT NULL, text TEXT,
        published_at TIMESTAMPTZ, received_at TIMESTAMPTZ NOT NULL,
        edited_at TIMESTAMPTZ, origin TEXT NOT NULL,
        PRIMARY KEY (channel_id, message_id))""",
    """CREATE TABLE IF NOT EXISTS live_events (
        id BIGSERIAL PRIMARY KEY, channel_id BIGINT NOT NULL, message_id BIGINT NOT NULL,
        kind TEXT NOT NULL, text TEXT, published_at TIMESTAMPTZ,
        edited_at TIMESTAMPTZ, recorded_at TIMESTAMPTZ NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS history_differences (
        id BIGSERIAL PRIMARY KEY, channel_id BIGINT NOT NULL, message_id BIGINT NOT NULL,
        live_text TEXT, history_text TEXT, live_published_at TIMESTAMPTZ,
        history_published_at TIMESTAMPTZ, live_edited_at TIMESTAMPTZ,
        history_edited_at TIMESTAMPTZ, observed_at TIMESTAMPTZ NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS history_sync_state (
        channel_id BIGINT PRIMARY KEY, oldest_collected_id BIGINT, newest_collected_id BIGINT,
        total_collected BIGINT NOT NULL DEFAULT 0, last_synced_at TIMESTAMPTZ,
        status TEXT, last_error TEXT)""",
    """CREATE TABLE IF NOT EXISTS recovery_state (
        channel_id BIGINT PRIMARY KEY, last_message_id BIGINT, last_event_at TIMESTAMPTZ,
        caught_up_at TIMESTAMPTZ, events_total BIGINT NOT NULL DEFAULT 0,
        status TEXT, last_error TEXT, updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
    """
    CREATE TABLE IF NOT EXISTS sources (
        id BIGSERIAL PRIMARY KEY,
        channel_id BIGINT NOT NULL UNIQUE,
        username TEXT,
        title TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS history_signals (
        id BIGSERIAL PRIMARY KEY,
        channel_id BIGINT NOT NULL,
        message_id BIGINT NOT NULL,
        symbol TEXT NOT NULL,
        side TEXT NOT NULL,
        entry_type TEXT NOT NULL,
        entries JSONB NOT NULL DEFAULT '[]'::jsonb,
        entry_note TEXT,
        stop_loss DOUBLE PRECISION NOT NULL,
        stop_note TEXT,
        extra_stops JSONB NOT NULL DEFAULT '[]'::jsonb,
        targets JSONB NOT NULL DEFAULT '[]'::jsonb,
        target_note TEXT,
        leverage TEXT,
        confidence DOUBLE PRECISION NOT NULL,
        warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
        source_text TEXT,
        published_at TIMESTAMPTZ,
        parser_version TEXT NOT NULL,
        extracted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE (channel_id, message_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_history_signals_channel_published ON history_signals (channel_id, published_at)",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS extra_stops JSONB NOT NULL DEFAULT '[]'::jsonb",
    """
    CREATE TABLE IF NOT EXISTS live_signals (
        id BIGSERIAL PRIMARY KEY,
        channel_id BIGINT NOT NULL,
        message_id BIGINT NOT NULL,
        symbol TEXT NOT NULL,
        side TEXT NOT NULL,
        entry_type TEXT NOT NULL,
        entries JSONB NOT NULL DEFAULT '[]'::jsonb,
        entry_note TEXT,
        stop_loss DOUBLE PRECISION NOT NULL,
        stop_note TEXT,
        extra_stops JSONB NOT NULL DEFAULT '[]'::jsonb,
        targets JSONB NOT NULL DEFAULT '[]'::jsonb,
        target_note TEXT,
        leverage TEXT,
        confidence DOUBLE PRECISION NOT NULL,
        warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
        source_text TEXT,
        published_at TIMESTAMPTZ,
        parser_version TEXT NOT NULL,
        extracted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE (channel_id, message_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_live_signals_channel_published ON live_signals (channel_id, published_at)",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS extra_stops JSONB NOT NULL DEFAULT '[]'::jsonb",
    "ALTER TABLE recovery_state ADD COLUMN IF NOT EXISTS live_started_at TIMESTAMPTZ",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS duplicate_of BIGINT",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS duplicate_reason TEXT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS duplicate_of BIGINT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS duplicate_reason TEXT",
    "CREATE INDEX IF NOT EXISTS idx_history_signals_duplicate_of ON history_signals (duplicate_of)",
    "CREATE INDEX IF NOT EXISTS idx_live_signals_duplicate_of ON live_signals (duplicate_of)",
    "ALTER TABLE recovery_state ADD COLUMN IF NOT EXISTS live_started_at TIMESTAMPTZ",
    "ALTER TABLE live_messages ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ",
    """CREATE OR REPLACE VIEW unique_history_signals AS
        SELECT * FROM history_signals WHERE duplicate_of IS NULL""",
    """CREATE OR REPLACE VIEW unique_live_signals AS
        SELECT * FROM live_signals WHERE duplicate_of IS NULL""",
)


@dataclass(frozen=True)
class MessageRow:
    channel_id: int
    message_id: int
    text: str | None
    published_at: datetime | None
    received_at: datetime
    edited_at: datetime | None


@dataclass(frozen=True)
class SyncState:
    channel_id: int
    oldest_collected_id: int | None
    newest_collected_id: int | None
    total_collected: int
    last_synced_at: datetime | None
    status: str | None
    last_error: str | None


@dataclass(frozen=True)
class LiveState:
    channel_id: int
    last_message_id: int | None
    last_event_at: datetime | None
    caught_up_at: datetime | None
    events_total: int
    status: str | None
    last_error: str | None
    updated_at: datetime | None
    live_started_at: datetime | None = None


class Database:
    """Thin wrapper around a psycopg connection (commit is explicit)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._conn: psycopg.Connection | None = None

    def connect(self) -> "Database":
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self._dsn, connect_timeout=10)
        return self

    @property
    def conn(self) -> psycopg.Connection:
        if self._conn is None or self._conn.closed:
            raise RuntimeError("Database is not connected")
        return self._conn

    def close(self) -> None:
        if self._conn is not None and not self._conn.closed:
            self._conn.close()
        self._conn = None

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def __enter__(self) -> "Database":
        return self.connect()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # --- schema ---------------------------------------------------------
    def ensure_schema(self) -> None:
        with self.conn.cursor() as cur:
            for statement in SCHEMA_STATEMENTS:
                cur.execute(statement)
        self.conn.commit()

    # --- sources --------------------------------------------------------
    def insert_history_messages(self, rows: Iterable[MessageRow], *, origin: str = "backfill") -> int:
        inserted = 0
        with self.conn.cursor() as cur:
            for row in rows:
                cur.execute("""INSERT INTO history_messages
                    (channel_id, message_id, text, published_at, received_at, edited_at, origin)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (channel_id, message_id) DO NOTHING""",
                    (row.channel_id, row.message_id, row.text, row.published_at,
                     row.received_at, row.edited_at, origin))
                inserted += int(cur.rowcount or 0)
        return inserted

    def insert_live_message(self, row: MessageRow) -> bool:
        with self.conn.cursor() as cur:
            cur.execute("""INSERT INTO live_messages
                (channel_id, message_id, text, published_at, received_at, edited_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (channel_id, message_id) DO NOTHING""",
                (row.channel_id, row.message_id, row.text, row.published_at, row.received_at, row.edited_at))
            return bool(cur.rowcount)

    def get_live_message(self, channel_id: int, message_id: int) -> dict[str, Any] | None:
        with self.conn.cursor() as cur:
            cur.execute("SELECT text, edited_at, published_at FROM live_messages WHERE channel_id=%s AND message_id=%s",
                        (channel_id, message_id))
            row = cur.fetchone()
        return {"text": row[0], "edited_at": row[1], "published_at": row[2]} if row else None

    def get_history_message(self, channel_id: int, message_id: int) -> dict[str, Any] | None:
        with self.conn.cursor() as cur:
            cur.execute("SELECT text, edited_at, published_at FROM history_messages WHERE channel_id=%s AND message_id=%s",
                        (channel_id, message_id))
            row = cur.fetchone()
        return {"text": row[0], "edited_at": row[1], "published_at": row[2]} if row else None

    def mark_live_deleted(self, channel_id: int, message_ids: Iterable[int], *,
                          deleted_at: datetime) -> int:
        """Tag live messages and their signals as deleted; return how many live messages exist."""
        ids = [int(i) for i in message_ids]
        if not ids:
            return 0
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE live_messages SET deleted_at = COALESCE(deleted_at, %s)
                   WHERE channel_id = %s AND message_id = ANY(%s)""",
                (deleted_at, channel_id, ids),
            )
            marked = int(cur.rowcount or 0)
            cur.execute(
                """UPDATE live_signals SET deleted_at = COALESCE(deleted_at, %s)
                   WHERE channel_id = %s AND message_id = ANY(%s)""",
                (deleted_at, channel_id, ids),
            )
        return marked

    def list_live_message_ids(self, channel_id: int, *, after_id: int, upto_id: int) -> list[int]:
        """Non-deleted live message ids in (after_id, upto_id] for gap deletion detection."""
        with self.conn.cursor() as cur:
            cur.execute(
                """SELECT message_id FROM live_messages
                   WHERE channel_id = %s AND message_id > %s AND message_id <= %s
                     AND deleted_at IS NULL
                   ORDER BY message_id""",
                (channel_id, after_id, upto_id),
            )
            return [int(r[0]) for r in cur.fetchall()]

    def add_live_event(self, channel_id: int, message_id: int, *, kind: str,
                       text: str | None, published_at: datetime | None,
                       edited_at: datetime | None, recorded_at: datetime) -> None:
        with self.conn.cursor() as cur:
            cur.execute("""INSERT INTO live_events (channel_id, message_id, kind, text,
                published_at, edited_at, recorded_at) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (channel_id, message_id, kind, text, published_at, edited_at, recorded_at))

    def record_history_difference(self, channel_id: int, message_id: int, *,
                                  live_text: str | None, history_text: str | None,
                                  observed_at: datetime, live_published_at: datetime | None = None,
                                  history_published_at: datetime | None = None,
                                  live_edited_at: datetime | None = None,
                                  history_edited_at: datetime | None = None) -> None:
        with self.conn.cursor() as cur:
            cur.execute("""INSERT INTO history_differences
                (channel_id, message_id, live_text, history_text, live_published_at,
                 history_published_at, live_edited_at, history_edited_at, observed_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (channel_id, message_id, live_text, history_text, live_published_at,
                 history_published_at, live_edited_at, history_edited_at, observed_at))

    # --- signals --------------------------------------------------------
    _SIGNAL_INSERT_SQL = (
        "INSERT INTO {table} (channel_id, message_id, symbol, side, entry_type, entries, entry_note,"
        "stop_loss, stop_note, extra_stops, targets, target_note, leverage, confidence, warnings, source_text,"
        " published_at, parser_version)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (channel_id, message_id) DO NOTHING"
    )

    @staticmethod
    def _signal_params(row: dict[str, Any]) -> tuple[Any, ...]:
        return (
            row["channel_id"], row["message_id"], row["symbol"], row["side"], row["entry_type"],
            Jsonb(row.get("entries") or []), row.get("entry_note"), row["stop_loss"],
            row.get("stop_note"), Jsonb(row.get("extra_stops") or []),
            Jsonb(row.get("targets") or []), row.get("target_note"),
            row.get("leverage"), row["confidence"], Jsonb(row.get("warnings") or []),
            row.get("source_text"), row.get("published_at"), row["parser_version"],
        )

    def _insert_signals(self, table: str, rows: Iterable[dict[str, Any]]) -> int:
        inserted = 0
        sql = self._SIGNAL_INSERT_SQL.format(table=table)
        with self.conn.cursor() as cur:
            for row in rows:
                cur.execute(sql, self._signal_params(row))
                inserted += int(cur.rowcount or 0)
        return inserted

    def insert_history_signals(self, rows: Iterable[dict[str, Any]]) -> int:
        return self._insert_signals("history_signals", rows)

    def insert_live_signal(self, row: dict[str, Any]) -> bool:
        return self._insert_signals("live_signals", [row]) > 0

    def insert_live_signals(self, rows: Iterable[dict[str, Any]]) -> int:
        return self._insert_signals("live_signals", rows)

    def list_unprocessed_history_messages(self, channel_id: int | None = None) -> list[dict[str, Any]]:
        sql = """SELECT m.channel_id, m.message_id, m.text, m.published_at
            FROM history_messages m
            LEFT JOIN history_signals s
              ON s.channel_id = m.channel_id AND s.message_id = m.message_id
            WHERE s.id IS NULL AND m.text IS NOT NULL AND m.text <> ''"""
        params: list[Any] = []
        if channel_id is not None:
            sql += " AND m.channel_id = %s"
            params.append(channel_id)
        sql += " ORDER BY m.channel_id, m.message_id"
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return [
                {"channel_id": r[0], "message_id": r[1], "text": r[2], "published_at": r[3]}
                for r in cur.fetchall()
            ]

    def list_unprocessed_live_messages(self, channel_id: int | None = None) -> list[dict[str, Any]]:
        sql = """SELECT m.channel_id, m.message_id, m.text, m.published_at
            FROM live_messages m
            LEFT JOIN live_signals s
              ON s.channel_id = m.channel_id AND s.message_id = m.message_id
            WHERE s.id IS NULL AND m.text IS NOT NULL AND m.text <> ''
              AND m.deleted_at IS NULL"""
        params: list[Any] = []
        if channel_id is not None:
            sql += " AND m.channel_id = %s"
            params.append(channel_id)
        sql += " ORDER BY m.channel_id, m.message_id"
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return [
                {"channel_id": r[0], "message_id": r[1], "text": r[2], "published_at": r[3]}
                for r in cur.fetchall()
            ]

    def list_signals_for_dedupe(self, kind: str) -> list[dict[str, Any]]:
        if kind == "history":
            table = "history_signals"
            deleted_filter = ""
        elif kind == "live":
            table = "live_signals"
            deleted_filter = " AND s.deleted_at IS NULL"
        else:
            raise ValueError(f"Unknown signal kind: {kind}")
        sql = f"""SELECT s.id, s.channel_id,
                         COALESCE(src.username, CAST(s.channel_id AS TEXT)) AS source_name,
                         s.message_id, s.published_at, s.symbol, s.side, s.entry_type,
                         s.entries, s.stop_loss, s.targets
                  FROM {table} s
                  LEFT JOIN sources src ON src.channel_id = s.channel_id
                  WHERE TRUE{deleted_filter}
                  ORDER BY s.published_at NULLS LAST, s.message_id, s.id"""
        with self.conn.cursor() as cur:
            cur.execute(sql)
            columns = [desc.name for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def apply_signal_duplicates(self, kind: str, duplicates: dict[int, tuple[int, str]]) -> int:
        if kind == "history":
            table = "history_signals"
        elif kind == "live":
            table = "live_signals"
        else:
            raise ValueError(f"Unknown signal kind: {kind}")
        with self.conn.cursor() as cur:
            cur.execute(f"UPDATE {table} SET duplicate_of = NULL, duplicate_reason = NULL")
            if duplicates:
                cur.executemany(
                    f"UPDATE {table} SET duplicate_of = %s, duplicate_reason = %s WHERE id = %s",
                    [(canonical_id, reason, duplicate_id)
                     for duplicate_id, (canonical_id, reason) in duplicates.items()],
                )
        return len(duplicates)

    def signal_totals(self) -> dict[str, int]:
        with self.conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM history_signals")
            history = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM live_signals")
            live = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM history_signals WHERE duplicate_of IS NULL")
            unique_history = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM live_signals WHERE duplicate_of IS NULL")
            unique_live = int(cur.fetchone()[0])
        return {
            "history_signals": history,
            "live_signals": live,
            "unique_history_signals": unique_history,
            "unique_live_signals": unique_live,
        }

    # --- sources --------------------------------------------------------
    def upsert_source(self, channel_id: int, username: str | None = None, title: str | None = None) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sources (channel_id, username, title)
                VALUES (%s, %s, %s)
                ON CONFLICT (channel_id) DO UPDATE SET
                    username = COALESCE(EXCLUDED.username, sources.username),
                    title = COALESCE(EXCLUDED.title, sources.title),
                    updated_at = now()
                """,
                (channel_id, username, title),
            )

    def list_sources(self) -> list[dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute("SELECT channel_id, username, title FROM sources ORDER BY username NULLS LAST, channel_id")
            return [
                {"channel_id": row[0], "username": row[1], "title": row[2]}
                for row in cur.fetchall()
            ]

    # --- history_sync_state ---------------------------------------------
    def get_sync_state(self, channel_id: int) -> SyncState | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT channel_id, oldest_collected_id, newest_collected_id, total_collected,
                       last_synced_at, status, last_error
                FROM history_sync_state WHERE channel_id = %s
                """,
                (channel_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return SyncState(
            channel_id=int(row[0]),
            oldest_collected_id=int(row[1]) if row[1] is not None else None,
            newest_collected_id=int(row[2]) if row[2] is not None else None,
            total_collected=int(row[3] or 0),
            last_synced_at=row[4],
            status=row[5],
            last_error=row[6],
        )

    def update_sync_state(
        self,
        channel_id: int,
        *,
        oldest_collected_id: int | None,
        newest_collected_id: int | None,
        total_collected: int,
        status: str,
        last_error: str | None = None,
        synced_at: datetime | None = None,
    ) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO history_sync_state (channel_id, oldest_collected_id, newest_collected_id,
                                        total_collected, last_synced_at, status, last_error)
                VALUES (%s, %s, %s, %s, COALESCE(%s, now()), %s, %s)
                ON CONFLICT (channel_id) DO UPDATE SET
                    oldest_collected_id = EXCLUDED.oldest_collected_id,
                    newest_collected_id = EXCLUDED.newest_collected_id,
                    total_collected = EXCLUDED.total_collected,
                    last_synced_at = EXCLUDED.last_synced_at,
                    status = EXCLUDED.status,
                    last_error = EXCLUDED.last_error
                """,
                (channel_id, oldest_collected_id, newest_collected_id, total_collected,
                 synced_at, status, last_error),
            )

    # --- messages -------------------------------------------------------
    def history_stats(self, channel_id: int) -> dict[str, Any]:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*), min(message_id), max(message_id), min(published_at), max(published_at)
                FROM history_messages WHERE channel_id = %s
                """,
                (channel_id,),
            )
            row = cur.fetchone()
        return {
            "count": int(row[0] or 0),
            "min_message_id": row[1],
            "max_message_id": row[2],
            "min_published_at": row[3],
            "max_published_at": row[4],
        }

    # --- live collector helpers ----------------------------------------
    def get_live_state(self, channel_id: int) -> LiveState | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT channel_id, last_message_id, last_event_at, caught_up_at,
                       events_total, status, last_error, updated_at, live_started_at
                FROM recovery_state WHERE channel_id = %s
                """,
                (channel_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return LiveState(
            channel_id=int(row[0]),
            last_message_id=int(row[1]) if row[1] is not None else None,
            last_event_at=row[2],
            caught_up_at=row[3],
            events_total=int(row[4] or 0),
            status=row[5],
            last_error=row[6],
            updated_at=row[7],
            live_started_at=row[8],
        )

    def ensure_live_started(self, channel_id: int, started_at: datetime) -> None:
        """Pin the monitoring start for a channel once; later runs never move it."""
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO recovery_state (channel_id, live_started_at)
                VALUES (%s, %s)
                ON CONFLICT (channel_id) DO UPDATE SET
                    live_started_at = COALESCE(recovery_state.live_started_at, EXCLUDED.live_started_at)
                """,
                (channel_id, started_at),
            )

    def upsert_live_state(
        self,
        channel_id: int,
        *,
        last_message_id: int | None,
        last_event_at: datetime | None,
        caught_up_at: datetime | None,
        events_total: int,
        status: str,
        last_error: str | None = None,
        live_started_at: datetime | None = None,
    ) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO recovery_state (channel_id, last_message_id, last_event_at, caught_up_at,
                                        events_total, status, last_error, updated_at, live_started_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, now(), %s)
                ON CONFLICT (channel_id) DO UPDATE SET
                    last_message_id = EXCLUDED.last_message_id,
                    last_event_at = EXCLUDED.last_event_at,
                    caught_up_at = EXCLUDED.caught_up_at,
                    events_total = EXCLUDED.events_total,
                    status = EXCLUDED.status,
                    last_error = EXCLUDED.last_error,
                    updated_at = now(),
                    live_started_at = COALESCE(recovery_state.live_started_at, EXCLUDED.live_started_at)
                """,
                (channel_id, last_message_id, last_event_at, caught_up_at,
                 events_total, status, last_error, live_started_at),
            )

    # --- reporting ------------------------------------------------------
    def totals(self) -> dict[str, Any]:
        with self.conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM live_messages")
            live_messages = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM history_messages")
            history_messages = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM live_events")
            live_events = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM history_differences")
            differences = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM sources")
            sources = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM history_signals")
            history_signals = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM live_signals")
            live_signals = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM history_signals WHERE duplicate_of IS NULL")
            unique_history_signals = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM live_signals WHERE duplicate_of IS NULL")
            unique_live_signals = int(cur.fetchone()[0])
            cur.execute("SELECT pg_database_size(current_database())")
            db_size = int(cur.fetchone()[0])
            cur.execute(
                """
                SELECT relname, pg_total_relation_size(relid)
                FROM pg_catalog.pg_statio_user_tables
                WHERE schemaname = 'public'
                ORDER BY relname
                """
            )
            tables = {name: int(size) for name, size in cur.fetchall()}
        return {
            "live_messages": live_messages,
            "history_messages": history_messages,
            "live_events": live_events,
            "history_differences": differences,
            "sources": sources,
            "history_signals": history_signals,
            "live_signals": live_signals,
            "unique_history_signals": unique_history_signals,
            "unique_live_signals": unique_live_signals,
            "db_size_bytes": db_size,
            "table_sizes_bytes": tables,
        }
