"""PostgreSQL persistence layer for Signal Collector (psycopg 3, plain SQL).

Tables: sources, messages, sync_state. No ORM, no migrations tooling yet.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Sequence

import psycopg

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
    CREATE TABLE IF NOT EXISTS messages (
        id BIGSERIAL PRIMARY KEY,
        channel_id BIGINT NOT NULL,
        message_id BIGINT NOT NULL,
        text TEXT,
        published_at TIMESTAMPTZ,
        received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        edited_at TIMESTAMPTZ,
        deleted_at TIMESTAMPTZ,
        UNIQUE (channel_id, message_id)
    )
    """,
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ",
    "CREATE INDEX IF NOT EXISTS idx_messages_channel_published ON messages (channel_id, published_at)",
    """
    CREATE TABLE IF NOT EXISTS message_versions (
        id BIGSERIAL PRIMARY KEY,
        channel_id BIGINT NOT NULL,
        message_id BIGINT NOT NULL,
        version INT NOT NULL,
        text TEXT,
        published_at TIMESTAMPTZ,
        edited_at TIMESTAMPTZ,
        recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        reason TEXT NOT NULL,
        UNIQUE (channel_id, message_id, version)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_message_versions_channel_message ON message_versions (channel_id, message_id)",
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
    """
    CREATE TABLE IF NOT EXISTS live_state (
        channel_id BIGINT PRIMARY KEY,
        last_message_id BIGINT,
        last_event_at TIMESTAMPTZ,
        caught_up_at TIMESTAMPTZ,
        events_total BIGINT NOT NULL DEFAULT 0,
        status TEXT,
        last_error TEXT,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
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
    def insert_message(self, row: MessageRow) -> bool:
        """Insert a single row; returns True only when it was new."""
        return self.insert_messages([row]) == 1

    def get_message(self, channel_id: int, message_id: int) -> dict[str, Any] | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT text, published_at, received_at, edited_at, deleted_at
                FROM messages WHERE channel_id = %s AND message_id = %s
                """,
                (channel_id, message_id),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return {"text": row[0], "published_at": row[1], "received_at": row[2],
                "edited_at": row[3], "deleted_at": row[4]}

    def add_message_version(
        self,
        channel_id: int,
        message_id: int,
        *,
        text: str | None,
        published_at: datetime | None,
        edited_at: datetime | None,
        reason: str,
        recorded_at: datetime | None = None,
    ) -> int:
        """Append a new version row for the message and return its version number."""
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(MAX(version), 0) FROM message_versions WHERE channel_id = %s AND message_id = %s",
                (channel_id, message_id),
            )
            version = int(cur.fetchone()[0]) + 1
            cur.execute(
                """
                INSERT INTO message_versions (channel_id, message_id, version, text,
                                              published_at, edited_at, recorded_at, reason)
                VALUES (%s, %s, %s, %s, %s, %s, COALESCE(%s, now()), %s)
                ON CONFLICT (channel_id, message_id, version) DO NOTHING
                """,
                (channel_id, message_id, version, text, published_at, edited_at, recorded_at, reason),
            )
        return version

    def prune_message_versions(self, channel_id: int, message_id: int, *, keep_from_version: int) -> int:
        """Remove older versions (< keep_from_version). Used unless the user authorized keeping them."""
        with self.conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM message_versions
                WHERE channel_id = %s AND message_id = %s AND version < %s
                """,
                (channel_id, message_id, keep_from_version),
            )
            return int(cur.rowcount or 0)

    def update_message_content(
        self, channel_id: int, message_id: int, *, text: str | None, edited_at: datetime | None
    ) -> int:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                UPDATE messages SET text = %s, edited_at = COALESCE(%s, edited_at)
                WHERE channel_id = %s AND message_id = %s
                """,
                (text, edited_at, channel_id, message_id),
            )
            return int(cur.rowcount or 0)

    def mark_messages_deleted(
        self, channel_id: int, message_ids: Sequence[int], *, deleted_at: datetime | None = None
    ) -> int:
        ids = [int(mid) for mid in message_ids]
        if not ids:
            return 0
        with self.conn.cursor() as cur:
            cur.execute(
                """
                UPDATE messages SET deleted_at = COALESCE(deleted_at, %s, now())
                WHERE channel_id = %s AND message_id = ANY(%s)
                """,
                (deleted_at, channel_id, ids),
            )
            return int(cur.rowcount or 0)

    def get_live_state(self, channel_id: int) -> LiveState | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT channel_id, last_message_id, last_event_at, caught_up_at,
                       events_total, status, last_error, updated_at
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
    ) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO recovery_state (channel_id, last_message_id, last_event_at, caught_up_at,
                                        events_total, status, last_error, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (channel_id) DO UPDATE SET
                    last_message_id = EXCLUDED.last_message_id,
                    last_event_at = EXCLUDED.last_event_at,
                    caught_up_at = EXCLUDED.caught_up_at,
                    events_total = EXCLUDED.events_total,
                    status = EXCLUDED.status,
                    last_error = EXCLUDED.last_error,
                    updated_at = now()
                """,
                (channel_id, last_message_id, last_event_at, caught_up_at,
                 events_total, status, last_error),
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
            cur.execute("SELECT count(*) FROM messages")
            messages = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM messages WHERE deleted_at IS NOT NULL")
            deleted = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM message_versions")
            versions = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM sync_state")
            states = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM live_state")
            live_states = int(cur.fetchone()[0])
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
            "messages": messages,
            "deleted_messages": deleted,
            "message_versions": versions,
            "sync_states": states,
            "live_states": live_states,
            "db_size_bytes": db_size,
            "table_sizes_bytes": tables,
        }
