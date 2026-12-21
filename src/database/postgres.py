"""PostgreSQL persistence layer for Signal Collector (psycopg 3, plain SQL).

Tables: sources, messages, sync_state. No ORM, no migrations tooling yet.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Sequence

import psycopg

SCHEMA_STATEMENTS: tuple[str, ...] = (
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
    CREATE TABLE IF NOT EXISTS messages (
        id BIGSERIAL PRIMARY KEY,
        channel_id BIGINT NOT NULL,
        message_id BIGINT NOT NULL,
        text TEXT,
        published_at TIMESTAMPTZ,
        received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        edited_at TIMESTAMPTZ,
        UNIQUE (channel_id, message_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_messages_channel_published ON messages (channel_id, published_at)",
    """
    CREATE TABLE IF NOT EXISTS sync_state (
        channel_id BIGINT PRIMARY KEY,
        oldest_collected_id BIGINT,
        newest_collected_id BIGINT,
        total_collected BIGINT NOT NULL DEFAULT 0,
        last_synced_at TIMESTAMPTZ,
        status TEXT,
        last_error TEXT
    )
    """,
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

    # --- sync_state -----------------------------------------------------
    def get_sync_state(self, channel_id: int) -> SyncState | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT channel_id, oldest_collected_id, newest_collected_id, total_collected,
                       last_synced_at, status, last_error
                FROM sync_state WHERE channel_id = %s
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
                INSERT INTO sync_state (channel_id, oldest_collected_id, newest_collected_id,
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
    def insert_messages(self, rows: Iterable[MessageRow]) -> int:
        """Insert rows, silently skipping duplicates. Returns number of new rows."""
        inserted = 0
        with self.conn.cursor() as cur:
            for row in rows:
                cur.execute(
                    """
                    INSERT INTO messages (channel_id, message_id, text, published_at, received_at, edited_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (channel_id, message_id) DO NOTHING
                    """,
                    (row.channel_id, row.message_id, row.text, row.published_at,
                     row.received_at, row.edited_at),
                )
                if cur.rowcount and cur.rowcount > 0:
                    inserted += int(cur.rowcount)
        return inserted

    def message_stats(self, channel_id: int) -> dict[str, Any]:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*), min(message_id), max(message_id), min(published_at), max(published_at)
                FROM messages WHERE channel_id = %s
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

    # --- reporting ------------------------------------------------------
    def totals(self) -> dict[str, Any]:
        with self.conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM sources")
            sources = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM messages")
            messages = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM sync_state")
            states = int(cur.fetchone()[0])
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
            "sources": sources,
            "messages": messages,
            "sync_states": states,
            "db_size_bytes": db_size,
            "table_sizes_bytes": tables,
        }
