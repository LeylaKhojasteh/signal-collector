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

from ..extraction.pipeline import PARSER_VERSION

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS live_messages (
        channel_id BIGINT NOT NULL, message_id BIGINT NOT NULL, text TEXT,
        published_at TIMESTAMPTZ, received_at TIMESTAMPTZ NOT NULL,
        edited_at TIMESTAMPTZ, deleted_at TIMESTAMPTZ,
        is_forwarded BOOLEAN NOT NULL DEFAULT FALSE,
        origin TEXT NOT NULL DEFAULT 'live_observed',
        parser_version TEXT, parse_status TEXT,
        parse_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
        parse_processed_at TIMESTAMPTZ,
        PRIMARY KEY (channel_id, message_id))""",
    """CREATE TABLE IF NOT EXISTS history_messages (
        channel_id BIGINT NOT NULL, message_id BIGINT NOT NULL, text TEXT,
        published_at TIMESTAMPTZ, received_at TIMESTAMPTZ NOT NULL,
        edited_at TIMESTAMPTZ, origin TEXT NOT NULL,
        is_forwarded BOOLEAN NOT NULL DEFAULT FALSE,
        parser_version TEXT, parse_status TEXT,
        parse_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
        parse_processed_at TIMESTAMPTZ,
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
        base_asset TEXT, quote_asset TEXT, market_type TEXT,
        asset_class TEXT, exchange TEXT, instrument_key TEXT,
        signal_available_at TIMESTAMPTZ,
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
        deleted_at TIMESTAMPTZ,
        base_asset TEXT, quote_asset TEXT, market_type TEXT,
        asset_class TEXT, exchange TEXT, instrument_key TEXT,
        signal_available_at TIMESTAMPTZ,
        signal_origin TEXT NOT NULL DEFAULT 'live_observation',
        reparsed_signal JSONB, reparsed_status TEXT,
        reparsed_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
        reparsed_parser_version TEXT, reparsed_at TIMESTAMPTZ,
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
    "ALTER TABLE history_messages ADD COLUMN IF NOT EXISTS is_forwarded BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE history_messages ADD COLUMN IF NOT EXISTS parser_version TEXT",
    "ALTER TABLE history_messages ADD COLUMN IF NOT EXISTS parse_status TEXT",
    "ALTER TABLE history_messages ADD COLUMN IF NOT EXISTS parse_reasons JSONB NOT NULL DEFAULT '[]'::jsonb",
    "ALTER TABLE history_messages ADD COLUMN IF NOT EXISTS parse_processed_at TIMESTAMPTZ",
    "ALTER TABLE live_messages ADD COLUMN IF NOT EXISTS is_forwarded BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE live_messages ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'live_observed'",
    "ALTER TABLE live_messages ADD COLUMN IF NOT EXISTS parser_version TEXT",
    "ALTER TABLE live_messages ADD COLUMN IF NOT EXISTS parse_status TEXT",
    "ALTER TABLE live_messages ADD COLUMN IF NOT EXISTS parse_reasons JSONB NOT NULL DEFAULT '[]'::jsonb",
    "ALTER TABLE live_messages ADD COLUMN IF NOT EXISTS parse_processed_at TIMESTAMPTZ",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS base_asset TEXT",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS quote_asset TEXT",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS market_type TEXT",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS asset_class TEXT",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS exchange TEXT",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS instrument_key TEXT",
    "ALTER TABLE history_signals ADD COLUMN IF NOT EXISTS signal_available_at TIMESTAMPTZ",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS base_asset TEXT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS quote_asset TEXT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS market_type TEXT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS asset_class TEXT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS exchange TEXT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS instrument_key TEXT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS signal_available_at TIMESTAMPTZ",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS signal_origin TEXT NOT NULL DEFAULT 'live_observation'",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS reparsed_signal JSONB",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS reparsed_status TEXT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS reparsed_reasons JSONB NOT NULL DEFAULT '[]'::jsonb",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS reparsed_parser_version TEXT",
    "ALTER TABLE live_signals ADD COLUMN IF NOT EXISTS reparsed_at TIMESTAMPTZ",
    "CREATE INDEX IF NOT EXISTS idx_history_messages_parser_version ON history_messages (parser_version)",
    "CREATE INDEX IF NOT EXISTS idx_live_messages_parser_version ON live_messages (parser_version)",
    "CREATE INDEX IF NOT EXISTS idx_live_events_channel_message ON live_events (channel_id, message_id)",
    "CREATE INDEX IF NOT EXISTS idx_history_signals_instrument_key ON history_signals (instrument_key)",
    "CREATE INDEX IF NOT EXISTS idx_live_signals_instrument_key ON live_signals (instrument_key)",
    """CREATE OR REPLACE VIEW unique_history_signals AS
        SELECT * FROM history_signals
        WHERE duplicate_of IS NULL OR duplicate_reason LIKE '%_near_similarity'""",
    f"""CREATE OR REPLACE VIEW unique_live_signals AS
        SELECT
          s.id,
          s.channel_id,
          s.message_id,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'symbol' ELSE s.symbol END AS symbol,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'side' ELSE s.side END AS side,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'entry_type' ELSE s.entry_type END AS entry_type,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->'entries' ELSE s.entries END AS entries,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'entry_note' ELSE s.entry_note END AS entry_note,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN (s.reparsed_signal->>'stop_loss')::double precision
               ELSE s.stop_loss END AS stop_loss,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'stop_note' ELSE s.stop_note END AS stop_note,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->'targets' ELSE s.targets END AS targets,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'target_note' ELSE s.target_note END AS target_note,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'leverage' ELSE s.leverage END AS leverage,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN (s.reparsed_signal->>'confidence')::double precision
               ELSE s.confidence END AS confidence,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->'warnings' ELSE s.warnings END AS warnings,
          s.source_text,
          s.published_at,
          COALESCE(s.reparsed_parser_version, s.parser_version) AS parser_version,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_at ELSE s.extracted_at END AS extracted_at,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->'extra_stops' ELSE s.extra_stops END AS extra_stops,
          s.deleted_at,
          s.duplicate_of,
          s.duplicate_reason,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'base_asset' ELSE s.base_asset END AS base_asset,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'quote_asset' ELSE s.quote_asset END AS quote_asset,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'market_type' ELSE s.market_type END AS market_type,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'asset_class' ELSE s.asset_class END AS asset_class,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'exchange' ELSE s.exchange END AS exchange,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN s.reparsed_signal->>'instrument_key' ELSE s.instrument_key END AS instrument_key,
          CASE WHEN s.reparsed_status='SIGNAL'
               THEN (s.reparsed_signal->>'signal_available_at')::timestamptz
               ELSE s.signal_available_at END AS signal_available_at,
          s.signal_origin,
          s.reparsed_signal,
          s.reparsed_status,
          s.reparsed_reasons,
          s.reparsed_parser_version,
          s.reparsed_at
        FROM live_signals s
        WHERE s.deleted_at IS NULL
          AND (s.reparsed_status = 'SIGNAL'
               OR (s.reparsed_status IS NULL AND s.parser_version = '{PARSER_VERSION}'))
          AND NOT (COALESCE(
                CASE WHEN s.reparsed_status='SIGNAL'
                     THEN s.reparsed_signal->'warnings' ELSE s.warnings END,
                '[]'::jsonb) ? 'unresolved_symbol_conflict')
          AND (s.duplicate_of IS NULL OR s.duplicate_reason LIKE '%_near_similarity')""",
)


@dataclass(frozen=True)
class MessageRow:
    channel_id: int
    message_id: int
    text: str | None
    published_at: datetime | None
    received_at: datetime
    edited_at: datetime | None
    is_forwarded: bool = False
    origin: str = "live_observed"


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
                    (channel_id, message_id, text, published_at, received_at, edited_at,
                     origin, is_forwarded)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (channel_id, message_id) DO NOTHING""",
                    (row.channel_id, row.message_id, row.text, row.published_at,
                     row.received_at, row.edited_at, origin, bool(row.is_forwarded)))
                inserted += int(cur.rowcount or 0)
        return inserted

    def insert_live_message(self, row: MessageRow) -> bool:
        with self.conn.cursor() as cur:
            cur.execute("""INSERT INTO live_messages
                (channel_id, message_id, text, published_at, received_at, edited_at,
                 is_forwarded, origin)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (channel_id, message_id) DO NOTHING""",
                (row.channel_id, row.message_id, row.text, row.published_at,
                 row.received_at, row.edited_at, bool(row.is_forwarded), row.origin))
            return bool(cur.rowcount)

    def get_live_message(self, channel_id: int, message_id: int) -> dict[str, Any] | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """SELECT text, edited_at, published_at, received_at, is_forwarded, origin, deleted_at
                   FROM live_messages WHERE channel_id=%s AND message_id=%s""",
                (channel_id, message_id),
            )
            row = cur.fetchone()
        return (
            {"text": row[0], "edited_at": row[1], "published_at": row[2],
             "received_at": row[3], "is_forwarded": bool(row[4]), "origin": row[5],
             "deleted_at": row[6]}
            if row else None
        )

    def get_history_message(self, channel_id: int, message_id: int) -> dict[str, Any] | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """SELECT text, edited_at, published_at, received_at, is_forwarded
                   FROM history_messages WHERE channel_id=%s AND message_id=%s""",
                (channel_id, message_id),
            )
            row = cur.fetchone()
        return (
            {"text": row[0], "edited_at": row[1], "published_at": row[2],
             "received_at": row[3], "is_forwarded": bool(row[4])}
            if row else None
        )

    def update_history_message(
        self, channel_id: int, message_id: int, *, text: str | None,
        edited_at: datetime | None,
    ) -> bool:
        """Update a historical snapshot after an observed edit (never touches live)."""
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE history_messages SET text=%s, edited_at=COALESCE(%s, edited_at)
                   WHERE channel_id=%s AND message_id=%s""",
                (text, edited_at, channel_id, message_id),
            )
            return bool(cur.rowcount)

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
            cur.execute(
                """INSERT INTO live_events (channel_id, message_id, kind, text,
                       published_at, edited_at, recorded_at)
                   SELECT %s,%s,%s,%s,%s,%s,%s
                   WHERE NOT EXISTS (
                       SELECT 1 FROM live_events
                       WHERE channel_id=%s AND message_id=%s AND kind=%s
                         AND COALESCE(edited_at, 'epoch'::timestamptz)
                             IS NOT DISTINCT FROM COALESCE(%s::timestamptz, 'epoch'::timestamptz)
                         AND COALESCE(text, '') = COALESCE(%s, '')
                   )""",
                (channel_id, message_id, kind, text, published_at, edited_at, recorded_at,
                 channel_id, message_id, kind, edited_at, text),
            )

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
    _SIGNAL_COLUMNS = (
        "channel_id", "message_id", "symbol", "side", "entry_type", "entries", "entry_note",
        "stop_loss", "stop_note", "extra_stops", "targets", "target_note", "leverage",
        "confidence", "warnings", "source_text", "published_at", "parser_version",
        "base_asset", "quote_asset", "market_type", "asset_class", "exchange",
        "instrument_key", "signal_available_at",
    )

    @staticmethod
    def _signal_params(row: dict[str, Any], *, include_origin: bool = False) -> tuple[Any, ...]:
        values: tuple[Any, ...] = (
            row["channel_id"], row["message_id"], row["symbol"], row["side"], row["entry_type"],
            Jsonb(row.get("entries") or []), row.get("entry_note"), row["stop_loss"],
            row.get("stop_note"), Jsonb(row.get("extra_stops") or []),
            Jsonb(row.get("targets") or []), row.get("target_note"),
            row.get("leverage"), row["confidence"], Jsonb(row.get("warnings") or []),
            row.get("source_text"), row.get("published_at"), row["parser_version"],
            row.get("base_asset"), row.get("quote_asset"), row.get("market_type"),
            row.get("asset_class"), row.get("exchange"), row.get("instrument_key"),
            row.get("signal_available_at"),
        )
        if include_origin:
            values += (row.get("signal_origin") or "live_observation",)
        return values

    def _insert_signals(self, table: str, rows: Iterable[dict[str, Any]]) -> int:
        inserted = 0
        include_origin = table == "live_signals"
        columns = list(self._SIGNAL_COLUMNS)
        if include_origin:
            columns.append("signal_origin")
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join(['%s'] * len(columns))}) "
            "ON CONFLICT (channel_id, message_id) DO NOTHING"
        )
        with self.conn.cursor() as cur:
            for row in rows:
                cur.execute(sql, self._signal_params(row, include_origin=include_origin))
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

    # --- versioned extraction helpers ----------------------------------
    _SIGNAL_SELECT_COLUMNS = (
        "id", "channel_id", "message_id", "symbol", "side", "entry_type", "entries",
        "entry_note", "stop_loss", "stop_note", "extra_stops", "targets", "target_note",
        "leverage", "confidence", "warnings", "source_text", "published_at",
        "parser_version", "extracted_at", "base_asset", "quote_asset", "market_type",
        "asset_class", "exchange", "instrument_key", "signal_available_at",
        "duplicate_of", "duplicate_reason",
    )

    def list_messages_for_extraction(
        self,
        kind: str,
        parser_version: str,
        *,
        channel_id: int | None = None,
        force: bool = False,
        after: tuple[int, int] | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        if kind == "history":
            table = "history_messages"
            extra_filter = ""
            extra_cols = ""
        elif kind == "live":
            table = "live_messages"
            extra_filter = " AND m.deleted_at IS NULL"
            extra_cols = ", m.origin"
        else:
            raise ValueError(f"Unknown signal kind: {kind}")
        sql = f"""SELECT m.channel_id, m.message_id, m.text, m.published_at,
                         m.edited_at, m.received_at, m.is_forwarded,
                         m.parser_version, m.parse_status{extra_cols}
                  FROM {table} m
                  WHERE m.is_forwarded = FALSE AND m.text IS NOT NULL AND m.text <> ''
                    {extra_filter}
                    AND (%s OR m.parser_version IS DISTINCT FROM %s OR m.parse_status IS NULL)"""
        params: list[Any] = [force, parser_version]
        if channel_id is not None:
            sql += " AND m.channel_id = %s"
            params.append(channel_id)
        if after is not None:
            sql += " AND (m.channel_id, m.message_id) > (%s, %s)"
            params.extend([after[0], after[1]])
        sql += " ORDER BY m.channel_id, m.message_id LIMIT %s"
        params.append(max(1, int(limit)))
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            columns = [desc.name for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def list_signals_for_messages(
        self, kind: str, channel_id: int, message_ids: Iterable[int]
    ) -> dict[int, dict[str, Any]]:
        ids = [int(i) for i in message_ids]
        if kind == "history":
            table = "history_signals"
            extra = []
        elif kind == "live":
            table = "live_signals"
            extra = [
                "deleted_at", "signal_origin", "reparsed_signal", "reparsed_status",
                "reparsed_reasons", "reparsed_parser_version", "reparsed_at",
            ]
        else:
            raise ValueError(f"Unknown signal kind: {kind}")
        if not ids:
            return {}
        columns = list(self._SIGNAL_SELECT_COLUMNS) + extra
        with self.conn.cursor() as cur:
            cur.execute(
                f"SELECT {', '.join(columns)} FROM {table} "
                "WHERE channel_id = %s AND message_id = ANY(%s)",
                (channel_id, ids),
            )
            rows = [dict(zip(columns, row)) for row in cur.fetchall()]
        return {int(row["message_id"]): row for row in rows}

    def mark_messages_parsed(self, kind: str, rows: Iterable[tuple[Any, ...]]) -> int:
        if kind == "history":
            table = "history_messages"
        elif kind == "live":
            table = "live_messages"
        else:
            raise ValueError(f"Unknown signal kind: {kind}")
        params = list(rows)
        if not params:
            return 0
        with self.conn.cursor() as cur:
            cur.executemany(
                f"""UPDATE {table}
                    SET parser_version=%s, parse_status=%s, parse_reasons=%s,
                        parse_processed_at=%s
                    WHERE channel_id=%s AND message_id=%s""",
                [(parser_version, status, Jsonb(list(reasons)), processed_at,
                  channel_id, message_id)
                 for (channel_id, message_id, status, reasons, parser_version, processed_at)
                 in params],
            )
            return int(cur.rowcount or 0)

    def mark_history_signals_version(
        self, channel_id: int, message_ids: Iterable[int], parser_version: str
    ) -> int:
        ids = [int(i) for i in message_ids]
        if not ids:
            return 0
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE history_signals SET parser_version=%s, extracted_at=now()
                   WHERE channel_id=%s AND message_id = ANY(%s)""",
                (parser_version, channel_id, ids),
            )
            return int(cur.rowcount or 0)

    def upsert_history_signals(self, rows: Iterable[dict[str, Any]]) -> int:
        params: list[tuple[Any, ...]] = []
        columns = list(self._SIGNAL_COLUMNS)
        sql = (
            f"INSERT INTO history_signals ({', '.join(columns)}) "
            f"VALUES ({', '.join(['%s'] * len(columns))}) "
            "ON CONFLICT (channel_id, message_id) DO UPDATE SET "
            + ", ".join(f"{c}=EXCLUDED.{c}" for c in columns if c not in ("channel_id", "message_id"))
            + ", extracted_at=now()"
        )
        for row in rows:
            params.append(self._signal_params(row, include_origin=False))
        if not params:
            return 0
        with self.conn.cursor() as cur:
            cur.executemany(sql, params)
            return int(cur.rowcount or 0)

    def delete_history_signals(self, keys: Iterable[tuple[int, int]]) -> int:
        params = list(keys)
        if not params:
            return 0
        with self.conn.cursor() as cur:
            cur.executemany(
                "DELETE FROM history_signals WHERE channel_id=%s AND message_id=%s",
                params,
            )
            return int(cur.rowcount or 0)

    def update_live_signal_reparse(
        self,
        channel_id: int,
        message_id: int,
        *,
        reparsed_signal: dict[str, Any] | None,
        reparsed_status: str,
        reparsed_reasons: Iterable[str],
        parser_version: str,
        reparsed_at: datetime,
    ) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE live_signals
                   SET reparsed_signal=%s, reparsed_status=%s, reparsed_reasons=%s,
                       reparsed_parser_version=%s, reparsed_at=%s
                   WHERE channel_id=%s AND message_id=%s""",
                (Jsonb(reparsed_signal) if reparsed_signal is not None else None,
                 reparsed_status, Jsonb(list(reparsed_reasons)), parser_version,
                 reparsed_at, channel_id, message_id),
            )

    def mark_live_signals_reparsed_version(
        self, channel_id: int, message_ids: Iterable[int], parser_version: str
    ) -> int:
        """Advance parser metadata for identical interpretations without changing availability."""
        ids = [int(i) for i in message_ids]
        if not ids:
            return 0
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE live_signals SET reparsed_parser_version=%s
                   WHERE channel_id=%s AND message_id = ANY(%s)
                     AND reparsed_status IS NOT NULL""",
                (parser_version, channel_id, ids),
            )
            return int(cur.rowcount or 0)

    _REPEAT_NOTE_SQL = (
        r"'(enter(ed|ing)? again|enter it again|taken again|"
        r"bought again|imported again|we enter again|re-?entry|reenter|fall again)'"
    )

    def _dedupe_rows(self, kind: str, where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        if kind == "history":
            table = "history_signals"
            deleted_filter = ""
            fields = (
                "s.symbol, s.side, s.entry_type, s.entries, s.stop_loss, s.extra_stops, "
                "s.targets, s.base_asset, s.quote_asset, s.market_type, s.asset_class, "
                "s.exchange, s.instrument_key"
            )
            repeat_expr = (
                f"CASE WHEN s.source_text ~* {self._REPEAT_NOTE_SQL} "
                "THEN TRUE ELSE FALSE END AS explicit_repeat"
            )
        elif kind == "live":
            table = "live_signals"
            deleted_filter = " AND " + self._live_accepted_filter()

            def eff(key: str, raw: str) -> str:
                return (
                    f"CASE WHEN s.reparsed_status='SIGNAL' "
                    f"THEN s.reparsed_signal->>'{key}' ELSE s.{raw} END"
                )

            fields = (
                f"{eff('symbol', 'symbol')} AS symbol, {eff('side', 'side')} AS side, "
                f"{eff('entry_type', 'entry_type')} AS entry_type, "
                "CASE WHEN s.reparsed_status='SIGNAL' THEN s.reparsed_signal->'entries' "
                "ELSE s.entries END AS entries, "
                f"CASE WHEN s.reparsed_status='SIGNAL' "
                f"THEN (s.reparsed_signal->>'stop_loss')::double precision "
                f"ELSE s.stop_loss END AS stop_loss, "
                "CASE WHEN s.reparsed_status='SIGNAL' THEN s.reparsed_signal->'extra_stops' "
                "ELSE s.extra_stops END AS extra_stops, "
                "CASE WHEN s.reparsed_status='SIGNAL' THEN s.reparsed_signal->'targets' "
                "ELSE s.targets END AS targets, "
                f"{eff('base_asset', 'base_asset')} AS base_asset, "
                f"{eff('quote_asset', 'quote_asset')} AS quote_asset, "
                f"{eff('market_type', 'market_type')} AS market_type, "
                f"{eff('asset_class', 'asset_class')} AS asset_class, "
                f"{eff('exchange', 'exchange')} AS exchange, "
                f"{eff('instrument_key', 'instrument_key')} AS instrument_key"
            )
            repeat_expr = (
                "CASE WHEN (CASE WHEN s.reparsed_status='SIGNAL' "
                "THEN s.reparsed_signal->>'source_text' ELSE s.source_text END) "
                f"~* {self._REPEAT_NOTE_SQL} THEN TRUE ELSE FALSE END AS explicit_repeat"
            )
        else:
            raise ValueError(f"Unknown signal kind: {kind}")
        sql = f"""SELECT
                  s.id, s.channel_id,
                  COALESCE(src.username, CAST(s.channel_id AS TEXT)) AS source_name,
                  s.message_id, s.published_at, {fields},
                  s.duplicate_of, s.duplicate_reason, {repeat_expr}
                  FROM {table} s
                  LEFT JOIN sources src ON src.channel_id = s.channel_id
                  WHERE TRUE{deleted_filter}{where}
                  ORDER BY s.published_at NULLS LAST, s.message_id, s.id"""
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            columns = [desc.name for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def list_signals_for_dedupe(
        self, kind: str, *, since: datetime | None = None, until: datetime | None = None
    ) -> list[dict[str, Any]]:
        where = ""
        params: list[Any] = []
        if since is not None:
            where += " AND s.published_at >= %s"
            params.append(since)
        if until is not None:
            where += " AND s.published_at <= %s"
            params.append(until)
        return self._dedupe_rows(kind, where, tuple(params))

    def list_signals_by_ids(self, kind: str, ids: Iterable[int]) -> list[dict[str, Any]]:
        id_list = sorted({int(i) for i in ids})
        if not id_list:
            return []
        return self._dedupe_rows(kind, " AND s.id = ANY(%s)", (id_list,))

    def list_duplicate_children(
        self, kind: str, canonical_ids: Iterable[int]
    ) -> list[dict[str, Any]]:
        ids = sorted({int(i) for i in canonical_ids})
        if not ids:
            return []
        return self._dedupe_rows(kind, " AND s.duplicate_of = ANY(%s)", (ids,))

    def apply_signal_duplicates(
        self,
        kind: str,
        duplicates: dict[int, tuple[int, str]],
        *,
        scope_ids: Iterable[int] | None = None,
    ) -> int:
        if kind == "history":
            table = "history_signals"
        elif kind == "live":
            table = "live_signals"
        else:
            raise ValueError(f"Unknown signal kind: {kind}")
        with self.conn.cursor() as cur:
            if scope_ids is None:
                cur.execute(f"UPDATE {table} SET duplicate_of = NULL, duplicate_reason = NULL")
            else:
                ids = [int(i) for i in scope_ids]
                if ids:
                    cur.execute(
                        f"""UPDATE {table} SET duplicate_of = NULL, duplicate_reason = NULL
                            WHERE id = ANY(%s)""",
                        (ids,),
                    )
            if duplicates:
                cur.executemany(
                    f"UPDATE {table} SET duplicate_of = %s, duplicate_reason = %s WHERE id = %s",
                    [(canonical_id, reason, duplicate_id)
                     for duplicate_id, (canonical_id, reason) in duplicates.items()],
                )
        return len(duplicates)

    def _live_accepted_filter(self) -> str:
        return (
            "s.deleted_at IS NULL AND (s.reparsed_status = 'SIGNAL'"
            f" OR (s.reparsed_status IS NULL AND s.parser_version = '{PARSER_VERSION}'))"
            " AND NOT (COALESCE(CASE WHEN s.reparsed_status='SIGNAL'"
            " THEN s.reparsed_signal->'warnings' ELSE s.warnings END,"
            " '[]'::jsonb) ? 'unresolved_symbol_conflict')"
        )

    def recover_missing_live_availability(self) -> int:
        """Fill missing original live signal availability from existing evidence only."""
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE live_signals s
                   SET signal_available_at = GREATEST(
                       COALESCE(s.signal_available_at, m.received_at),
                       COALESCE(m.published_at, m.received_at),
                       m.received_at,
                       COALESCE(m.edited_at, m.received_at),
                       COALESCE((
                           SELECT max(e.recorded_at) FROM live_events e
                           WHERE e.channel_id = s.channel_id
                             AND e.message_id = s.message_id
                             AND e.kind = 'edit'
                       ), m.received_at)
                   )
                   FROM live_messages m
                   WHERE m.channel_id = s.channel_id
                     AND m.message_id = s.message_id
                     AND s.signal_origin = 'live_observation'
                     AND m.origin = 'live_observed'
                     AND m.received_at IS NOT NULL
                     AND (s.signal_available_at IS NULL
                          OR s.signal_available_at < GREATEST(
                              COALESCE(m.published_at, m.received_at), m.received_at))"""
            )
            return int(cur.rowcount or 0)

    def live_text_conflicts(
        self, channel_id: int, message_ids: Iterable[int]
    ) -> dict[int, list[tuple[str | None, str | None]]]:
        """Observed-vs-archive text conflicts retained by the migration audit."""
        ids = [int(i) for i in message_ids]
        if not ids:
            return {}
        with self.conn.cursor() as cur:
            cur.execute("SELECT to_regclass('archive_migration_conflicts')")
            if cur.fetchone()[0] is None:
                return {}
            cur.execute(
                """SELECT message_id, existing_value, archive_value
                   FROM archive_migration_conflicts
                   WHERE dataset='live' AND field='text'
                     AND channel_id=%s AND message_id = ANY(%s)
                   ORDER BY message_id""",
                (channel_id, ids),
            )
            out: dict[int, list[tuple[str | None, str | None]]] = {}
            for mid, existing, archive in cur.fetchall():
                out.setdefault(int(mid), []).append((existing, archive))
            return out

    def history_conflict_edit_times(
        self, channel_id: int, message_ids: Iterable[int]
    ) -> dict[int, datetime]:
        """Archive edited_at values retained in migration conflict audit records."""
        ids = [int(i) for i in message_ids]
        if not ids:
            return {}
        with self.conn.cursor() as cur:
            cur.execute("SELECT to_regclass('archive_migration_conflicts')")
            if cur.fetchone()[0] is None:
                return {}
            cur.execute(
                """SELECT message_id, archive_value::timestamptz
                   FROM archive_migration_conflicts
                   WHERE dataset='history' AND field='edited_at'
                     AND channel_id=%s AND message_id = ANY(%s)
                     AND archive_value IS NOT NULL""",
                (channel_id, ids),
            )
            return {int(row[0]): row[1] for row in cur.fetchall()}

    def signal_totals(self) -> dict[str, int]:
        with self.conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM history_signals")
            history = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM live_signals")
            live = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM history_signals WHERE duplicate_of IS NULL")
            canonical_history = int(cur.fetchone()[0])
            cur.execute(
                "SELECT count(*) FROM history_signals WHERE duplicate_of IS NULL "
                "OR duplicate_reason LIKE '%_near_similarity'"
            )
            exact_dedup_history = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT count(*) FROM live_signals s WHERE {self._live_accepted_filter()}"
            )
            accepted_live = int(cur.fetchone()[0])
            cur.execute(
                "SELECT count(*) FROM live_signals WHERE deleted_at IS NULL "
                "AND (reparsed_status='SIGNAL' OR (reparsed_status IS NULL "
                f"AND parser_version = '{PARSER_VERSION}'))"
            )
            parser_accepted_live = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT count(*) FROM live_signals s WHERE {self._live_accepted_filter()} "
                "AND s.duplicate_of IS NULL"
            )
            canonical_live = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT count(*) FROM live_signals s WHERE {self._live_accepted_filter()} "
                "AND (s.duplicate_of IS NULL OR s.duplicate_reason LIKE '%_near_similarity')"
            )
            exact_dedup_live = int(cur.fetchone()[0])
        return {
            "history_signals": history,
            "live_signals": live,
            "live_accepted_signals": accepted_live,
            "live_excluded_signals": parser_accepted_live - accepted_live,
            "unique_history_signals": exact_dedup_history,
            "unique_live_signals": exact_dedup_live,
            "canonical_history_signals": canonical_history,
            "canonical_live_signals": canonical_live,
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
            canonical_history_signals = int(cur.fetchone()[0])
            cur.execute(
                "SELECT count(*) FROM history_signals WHERE duplicate_of IS NULL "
                "OR duplicate_reason LIKE '%_near_similarity'"
            )
            exact_dedup_history_signals = int(cur.fetchone()[0])
            cur.execute(
                "SELECT count(*) FROM history_signals WHERE duplicate_reason LIKE '%_near_similarity'"
            )
            near_history_signals = int(cur.fetchone()[0])
            cur.execute(
                "SELECT count(*) FROM history_signals WHERE duplicate_reason LIKE '%_exact_duplicate'"
            )
            exact_dup_history_signals = int(cur.fetchone()[0])
            live_filter = self._live_accepted_filter()
            cur.execute(
                f"SELECT count(*) FROM live_signals s WHERE {live_filter}"
            )
            live_accepted_signals = int(cur.fetchone()[0])
            cur.execute(
                "SELECT count(*) FROM live_signals WHERE deleted_at IS NULL "
                "AND (reparsed_status='SIGNAL' OR (reparsed_status IS NULL "
                f"AND parser_version = '{PARSER_VERSION}'))"
            )
            parser_accepted_live = int(cur.fetchone()[0])
            live_excluded_signals = parser_accepted_live - live_accepted_signals
            cur.execute(
                "SELECT count(*) FROM live_signals WHERE deleted_at IS NULL "
                "AND reparsed_status IN ('INCOMPLETE', 'NON_SIGNAL')"
            )
            live_rejected_signals = int(cur.fetchone()[0])
            cur.execute(
                "SELECT count(*) FROM live_signals WHERE deleted_at IS NOT NULL"
            )
            live_deleted_signals = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT count(*) FROM live_signals s WHERE {live_filter} "
                "AND s.duplicate_of IS NULL"
            )
            canonical_live_signals = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT count(*) FROM live_signals s WHERE {live_filter} "
                "AND (s.duplicate_of IS NULL OR s.duplicate_reason LIKE '%_near_similarity')"
            )
            exact_dedup_live_signals = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT count(*) FROM live_signals s WHERE {live_filter} "
                "AND s.duplicate_reason LIKE '%_near_similarity'"
            )
            near_live_signals = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT count(*) FROM live_signals s WHERE {live_filter} "
                "AND s.duplicate_reason LIKE '%_exact_duplicate'"
            )
            exact_dup_live_signals = int(cur.fetchone()[0])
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
            "live_accepted_signals": live_accepted_signals,
            "live_excluded_signals": live_excluded_signals,
            "live_rejected_signals": live_rejected_signals,
            "live_deleted_signals": live_deleted_signals,
            "unique_history_signals": exact_dedup_history_signals,
            "unique_live_signals": exact_dedup_live_signals,
            "canonical_history_signals": canonical_history_signals,
            "canonical_live_signals": canonical_live_signals,
            "exact_dedup_history_signals": exact_dedup_history_signals,
            "exact_dedup_live_signals": exact_dedup_live_signals,
            "near_history_signals": near_history_signals,
            "near_live_signals": near_live_signals,
            "exact_dup_history_signals": exact_dup_history_signals,
            "exact_dup_live_signals": exact_dup_live_signals,
            "db_size_bytes": db_size,
            "table_sizes_bytes": tables,
        }
