"""Independent PostgreSQL storage for the complete channel history archive.

Everything lives in the ``history_archive`` schema and is schema-qualified.
This layer never reads or writes the live tables (or the legacy public history
tables), so collecting history cannot overwrite live observations or their
edit/delete evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

import psycopg
from psycopg.types.json import Jsonb

ARCHIVE_SCHEMA = "history_archive"

ARCHIVE_SCHEMA_STATEMENTS: tuple[str, ...] = (
    "CREATE SCHEMA IF NOT EXISTS history_archive",
    """
    CREATE TABLE IF NOT EXISTS history_archive.sources (
        channel_id BIGINT PRIMARY KEY,
        username TEXT,
        title TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS history_archive.messages (
        channel_id BIGINT NOT NULL,
        message_id BIGINT NOT NULL,
        text TEXT,
        published_at TIMESTAMPTZ,
        edited_at TIMESTAMPTZ,
        archived_at TIMESTAMPTZ NOT NULL,
        is_forwarded BOOLEAN NOT NULL DEFAULT FALSE,
        PRIMARY KEY (channel_id, message_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_archive_messages_channel_published "
    "ON history_archive.messages (channel_id, published_at)",
    """
    CREATE TABLE IF NOT EXISTS history_archive.signals (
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
        duplicate_of BIGINT,
        duplicate_reason TEXT,
        UNIQUE (channel_id, message_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_archive_signals_channel_published "
    "ON history_archive.signals (channel_id, published_at)",
    "CREATE INDEX IF NOT EXISTS idx_archive_signals_duplicate_of "
    "ON history_archive.signals (duplicate_of)",
    """
    CREATE TABLE IF NOT EXISTS history_archive.sync_state (
        channel_id BIGINT PRIMARY KEY,
        username TEXT,
        title TEXT,
        oldest_collected_id BIGINT,
        newest_collected_id BIGINT,
        total_collected BIGINT NOT NULL DEFAULT 0,
        telegram_total BIGINT,
        status TEXT NOT NULL DEFAULT 'pending',
        last_error TEXT,
        started_at TIMESTAMPTZ,
        last_synced_at TIMESTAMPTZ,
        completed_at TIMESTAMPTZ
    )
    """,
    """CREATE OR REPLACE VIEW history_archive.unique_signals AS
        SELECT * FROM history_archive.signals WHERE duplicate_of IS NULL""",
)


@dataclass(frozen=True)
class ArchiveMessageRow:
    channel_id: int
    message_id: int
    text: str | None
    published_at: datetime | None
    edited_at: datetime | None
    archived_at: datetime
    is_forwarded: bool = False


@dataclass(frozen=True)
class ArchiveSyncState:
    channel_id: int
    username: str | None
    title: str | None
    oldest_collected_id: int | None
    newest_collected_id: int | None
    total_collected: int
    telegram_total: int | None
    status: str
    last_error: str | None
    started_at: datetime | None
    last_synced_at: datetime | None
    completed_at: datetime | None


class HistoryArchive:
    """Thin psycopg wrapper dedicated to the ``history_archive`` schema."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._conn: psycopg.Connection | None = None

    def connect(self) -> "HistoryArchive":
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self._dsn, connect_timeout=10)
        return self

    @property
    def conn(self) -> psycopg.Connection:
        if self._conn is None or self._conn.closed:
            raise RuntimeError("History archive database is not connected")
        return self._conn

    def close(self) -> None:
        if self._conn is not None and not self._conn.closed:
            self._conn.close()
        self._conn = None

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def ensure_schema(self) -> None:
        with self.conn.cursor() as cur:
            for statement in ARCHIVE_SCHEMA_STATEMENTS:
                cur.execute(statement)
        self.conn.commit()

    def upsert_source(self, channel_id: int, *, username: str | None = None,
                      title: str | None = None) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO history_archive.sources (channel_id, username, title)
                VALUES (%s, %s, %s)
                ON CONFLICT (channel_id) DO UPDATE SET
                    username = COALESCE(EXCLUDED.username, history_archive.sources.username),
                    title = COALESCE(EXCLUDED.title, history_archive.sources.title),
                    updated_at = now()
                """,
                (channel_id, username, title),
            )

    def get_sync_state(self, channel_id: int) -> ArchiveSyncState | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT channel_id, username, title, oldest_collected_id, newest_collected_id,
                       total_collected, telegram_total, status, last_error,
                       started_at, last_synced_at, completed_at
                FROM history_archive.sync_state WHERE channel_id = %s
                """,
                (channel_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return ArchiveSyncState(
            channel_id=int(row[0]),
            username=row[1],
            title=row[2],
            oldest_collected_id=int(row[3]) if row[3] is not None else None,
            newest_collected_id=int(row[4]) if row[4] is not None else None,
            total_collected=int(row[5] or 0),
            telegram_total=int(row[6]) if row[6] is not None else None,
            status=row[7],
            last_error=row[8],
            started_at=row[9],
            last_synced_at=row[10],
            completed_at=row[11],
        )

    def update_sync_state(
        self,
        channel_id: int,
        *,
        username: str | None,
        title: str | None,
        oldest_collected_id: int | None,
        newest_collected_id: int | None,
        total_collected: int,
        telegram_total: int | None,
        status: str,
        last_error: str | None = None,
        started_at: datetime | None = None,
        completed_at: datetime | None = None,
        synced_at: datetime | None = None,
    ) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO history_archive.sync_state
                    (channel_id, username, title, oldest_collected_id, newest_collected_id,
                     total_collected, telegram_total, status, last_error, started_at,
                     last_synced_at, completed_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,
                        COALESCE(%s, now()), COALESCE(%s, now()), %s)
                ON CONFLICT (channel_id) DO UPDATE SET
                    username = EXCLUDED.username,
                    title = EXCLUDED.title,
                    oldest_collected_id = EXCLUDED.oldest_collected_id,
                    newest_collected_id = EXCLUDED.newest_collected_id,
                    total_collected = EXCLUDED.total_collected,
                    telegram_total = COALESCE(EXCLUDED.telegram_total,
                                              history_archive.sync_state.telegram_total),
                    status = EXCLUDED.status,
                    last_error = EXCLUDED.last_error,
                    started_at = COALESCE(history_archive.sync_state.started_at,
                                          EXCLUDED.started_at),
                    last_synced_at = EXCLUDED.last_synced_at,
                    completed_at = EXCLUDED.completed_at
                """,
                (channel_id, username, title, oldest_collected_id, newest_collected_id,
                 total_collected, telegram_total, status, last_error, started_at,
                 synced_at, completed_at),
            )

    def insert_archive_messages(self, rows: Iterable[ArchiveMessageRow]) -> int:
        params = [
            (row.channel_id, row.message_id, row.text, row.published_at,
             row.edited_at, row.archived_at, row.is_forwarded)
            for row in rows
        ]
        if not params:
            return 0
        with self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO history_archive.messages
                    (channel_id, message_id, text, published_at, edited_at,
                     archived_at, is_forwarded)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (channel_id, message_id) DO NOTHING
                """,
                params,
            )
            return int(cur.rowcount or 0)

    _SIGNAL_INSERT_SQL = (
        "INSERT INTO history_archive.signals"
        " (channel_id, message_id, symbol, side, entry_type, entries, entry_note,"
        "  stop_loss, stop_note, extra_stops, targets, target_note, leverage,"
        "  confidence, warnings, source_text, published_at, parser_version)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (channel_id, message_id) DO NOTHING"
    )

    @staticmethod
    def _signal_params(row: dict[str, Any]) -> tuple[Any, ...]:
        return (
            row["channel_id"], row["message_id"], row["symbol"], row["side"],
            row["entry_type"], Jsonb(row.get("entries") or []), row.get("entry_note"),
            row["stop_loss"], row.get("stop_note"),
            Jsonb(row.get("extra_stops") or []), Jsonb(row.get("targets") or []),
            row.get("target_note"), row.get("leverage"), row["confidence"],
            Jsonb(row.get("warnings") or []), row.get("source_text"),
            row.get("published_at"), row["parser_version"],
        )

    def insert_archive_signals(self, rows: Iterable[dict[str, Any]]) -> int:
        params = [self._signal_params(row) for row in rows]
        if not params:
            return 0
        with self.conn.cursor() as cur:
            cur.executemany(self._SIGNAL_INSERT_SQL, params)
            return int(cur.rowcount or 0)

    def list_unprocessed_archive_messages(
        self, channel_id: int | None = None
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT m.channel_id, m.message_id, m.text, m.published_at
            FROM history_archive.messages m
            LEFT JOIN history_archive.signals s
              ON s.channel_id = m.channel_id AND s.message_id = m.message_id
            WHERE s.id IS NULL
              AND m.is_forwarded = FALSE
              AND m.text IS NOT NULL AND m.text <> ''
        """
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

    def archive_totals(self) -> dict[str, Any]:
        with self.conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM history_archive.messages")
            messages = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM history_archive.signals")
            signals = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM history_archive.sync_state WHERE status = 'complete'")
            completed = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM history_archive.sync_state")
            channels = int(cur.fetchone()[0])
            cur.execute("SELECT COALESCE(sum(total_collected), 0) FROM history_archive.sync_state")
            tracked = int(cur.fetchone()[0])
            cur.execute("SELECT COALESCE(sum(telegram_total), 0) FROM history_archive.sync_state")
            estimated = int(cur.fetchone()[0])
        return {
            "archive_messages": messages,
            "archive_signals": signals,
            "archive_completed_channels": completed,
            "archive_channels": channels,
            "archive_tracked_messages": tracked,
            "archive_telegram_total": estimated,
        }
