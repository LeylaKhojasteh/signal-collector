"""Safe consolidation of the legacy history_archive schema into HISTORY and LIVE.

Dry-run is read-only. Apply mode requires a verified full-history archive and a
backup dump; it never overwrites verified live observations and records
conflicting archive/live/history observations in audit tables.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb


class MigrationVerificationError(RuntimeError):
    pass


@dataclass
class MigrationReport:
    archive_schema: str = "history_archive"
    applied: bool = False
    verified_channels: int = 0
    verification_errors: list[str] = field(default_factory=list)
    archive_messages: int = 0
    archive_signals: int = 0
    pre_boundary_messages: int = 0
    post_boundary_messages: int = 0
    existing_history_messages: int = 0
    existing_live_messages: int = 0
    history_messages_to_insert: int = 0
    live_messages_to_insert: int = 0
    live_messages_preboundary_to_move: int = 0
    live_signals_preboundary_to_move: int = 0
    history_signals_to_insert: int = 0
    live_signals_to_insert: int = 0
    conflicts_history_rows: int = 0
    conflicts_live_rows: int = 0
    conflict_fields: int = 0
    history_messages_after: int = 0
    history_signals_after: int = 0
    live_messages_after: int = 0
    live_signals_after: int = 0
    orphan_signals: int = 0
    backup_file: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _schema(conn: psycopg.Connection, name: str) -> str:
    return sql.Identifier(name).as_string(conn)


def verify_archive_coverage(conn: psycopg.Connection, archive_schema: str) -> tuple[int, list[str], list[dict]]:
    a = _schema(conn, archive_schema)
    errors: list[str] = []
    details: list[dict] = []
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT ss.channel_id, ss.status, ss.total_collected, ss.oldest_collected_id,
                   ss.newest_collected_id, ss.completed_at,
                   COALESCE(m.cnt, 0), m.mn, m.mx, r.live_started_at,
                   COALESCE(null_pub.cnt, 0)
            FROM {a}.sync_state ss
            LEFT JOIN (
                SELECT channel_id, count(*) AS cnt, min(message_id) AS mn, max(message_id) AS mx
                FROM {a}.messages GROUP BY channel_id
            ) m ON m.channel_id = ss.channel_id
            LEFT JOIN (
                SELECT channel_id, count(*) AS cnt FROM {a}.messages
                WHERE published_at IS NULL GROUP BY channel_id
            ) null_pub ON null_pub.channel_id = ss.channel_id
            LEFT JOIN recovery_state r ON r.channel_id = ss.channel_id
            ORDER BY ss.channel_id
            """
        )
        for row in cur.fetchall():
            (cid, status, total, oldest, newest, completed_at, actual_count,
             actual_min, actual_max, live_started_at, null_pub) = row
            problems = []
            if status != "complete":
                problems.append(f"status={status}")
            if completed_at is None:
                problems.append("completed_at is null")
            if int(total or 0) != int(actual_count or 0):
                problems.append(f"count mismatch sync={total} actual={actual_count}")
            if actual_count and (int(oldest or -1) != int(actual_min) or int(newest or -1) != int(actual_max)):
                problems.append("message id bounds do not match actual rows")
            if live_started_at is None:
                problems.append("missing immutable live_started_at boundary")
            if int(null_pub or 0) > 0:
                problems.append(f"{null_pub} messages without published_at")
            for problem in problems:
                errors.append(f"channel {cid}: {problem}")
            details.append({
                "channel_id": int(cid),
                "verified": not problems,
                "messages": int(actual_count or 0),
                "oldest_id": actual_min,
                "newest_id": actual_max,
                "problems": problems,
            })
    verified = sum(1 for item in details if item["verified"])
    return verified, errors, details


def _count(cur: psycopg.Cursor, query: str, params: tuple | list = ()) -> int:
    cur.execute(query, params)
    return int(cur.fetchone()[0] or 0)


def build_plan(conn: psycopg.Connection, archive_schema: str) -> MigrationReport:
    a = _schema(conn, archive_schema)
    report = MigrationReport(archive_schema=archive_schema)
    verified, errors, _details = verify_archive_coverage(conn, archive_schema)
    report.verified_channels = verified
    report.verification_errors = errors
    with conn.cursor() as cur:
        report.archive_messages = _count(cur, f"SELECT count(*) FROM {a}.messages")
        report.archive_signals = _count(cur, f"SELECT count(*) FROM {a}.signals")
        report.existing_history_messages = _count(cur, "SELECT count(*) FROM history_messages")
        report.existing_live_messages = _count(cur, "SELECT count(*) FROM live_messages")
        report.pre_boundary_messages = _count(cur, f"""
            SELECT count(*) FROM {a}.messages a JOIN recovery_state r USING (channel_id)
            WHERE r.live_started_at IS NOT NULL AND a.published_at < r.live_started_at""")
        report.post_boundary_messages = _count(cur, f"""
            SELECT count(*) FROM {a}.messages a JOIN recovery_state r USING (channel_id)
            WHERE r.live_started_at IS NOT NULL AND a.published_at >= r.live_started_at""")
        report.history_messages_to_insert = _count(cur, f"""
            SELECT count(*) FROM {a}.messages a JOIN recovery_state r USING (channel_id)
            LEFT JOIN history_messages h ON h.channel_id=a.channel_id AND h.message_id=a.message_id
            WHERE r.live_started_at IS NOT NULL AND a.published_at < r.live_started_at
              AND h.message_id IS NULL""")
        report.live_messages_to_insert = _count(cur, f"""
            SELECT count(*) FROM {a}.messages a JOIN recovery_state r USING (channel_id)
            LEFT JOIN live_messages l ON l.channel_id=a.channel_id AND l.message_id=a.message_id
            WHERE r.live_started_at IS NOT NULL AND a.published_at >= r.live_started_at
              AND l.message_id IS NULL""")
        report.live_messages_preboundary_to_move = _count(cur, """
            SELECT count(*) FROM live_messages l JOIN recovery_state r USING (channel_id)
            WHERE r.live_started_at IS NOT NULL AND l.published_at < r.live_started_at""")
        report.live_signals_preboundary_to_move = _count(cur, """
            SELECT count(*) FROM live_signals s JOIN recovery_state r USING (channel_id)
            WHERE r.live_started_at IS NOT NULL AND s.published_at < r.live_started_at""")
        report.history_signals_to_insert = _count(cur, f"""
            SELECT count(*) FROM {a}.signals s
            JOIN {a}.messages m USING (channel_id, message_id)
            JOIN recovery_state r USING (channel_id)
            LEFT JOIN history_signals hs ON hs.channel_id=s.channel_id AND hs.message_id=s.message_id
            WHERE r.live_started_at IS NOT NULL AND m.published_at < r.live_started_at
              AND m.is_forwarded = FALSE AND hs.id IS NULL""")
        report.live_signals_to_insert = _count(cur, f"""
            SELECT count(*) FROM {a}.signals s
            JOIN {a}.messages m USING (channel_id, message_id)
            JOIN recovery_state r USING (channel_id)
            LEFT JOIN live_messages l ON l.channel_id=m.channel_id AND l.message_id=m.message_id
            LEFT JOIN live_signals ls ON ls.channel_id=s.channel_id AND ls.message_id=s.message_id
            WHERE r.live_started_at IS NOT NULL AND m.published_at >= r.live_started_at
              AND m.is_forwarded = FALSE AND l.message_id IS NULL AND ls.id IS NULL""")
        report.conflicts_history_rows = _count(cur, f"""
            SELECT count(*) FROM history_messages h JOIN {a}.messages a USING (channel_id, message_id)
            WHERE h.text IS DISTINCT FROM a.text OR h.edited_at IS DISTINCT FROM a.edited_at
               OR h.published_at IS DISTINCT FROM a.published_at""")
        report.conflicts_live_rows = _count(cur, f"""
            SELECT count(*) FROM live_messages l JOIN {a}.messages a USING (channel_id, message_id)
            WHERE l.text IS DISTINCT FROM a.text OR l.edited_at IS DISTINCT FROM a.edited_at
               OR l.published_at IS DISTINCT FROM a.published_at""")
        report.conflict_fields = (
            _count(cur, f"""SELECT count(*) FROM history_messages h JOIN {a}.messages a USING (channel_id, message_id)
                WHERE h.text IS DISTINCT FROM a.text""")
            + _count(cur, f"""SELECT count(*) FROM history_messages h JOIN {a}.messages a USING (channel_id, message_id)
                WHERE h.edited_at IS DISTINCT FROM a.edited_at""")
            + _count(cur, f"""SELECT count(*) FROM history_messages h JOIN {a}.messages a USING (channel_id, message_id)
                WHERE h.published_at IS DISTINCT FROM a.published_at""")
            + _count(cur, f"""SELECT count(*) FROM live_messages l JOIN {a}.messages a USING (channel_id, message_id)
                WHERE l.text IS DISTINCT FROM a.text""")
            + _count(cur, f"""SELECT count(*) FROM live_messages l JOIN {a}.messages a USING (channel_id, message_id)
                WHERE l.edited_at IS DISTINCT FROM a.edited_at""")
            + _count(cur, f"""SELECT count(*) FROM live_messages l JOIN {a}.messages a USING (channel_id, message_id)
                WHERE l.published_at IS DISTINCT FROM a.published_at""")
        )
    return report


def find_pg_dump() -> str | None:
    found = shutil.which("pg_dump")
    if found:
        return found
    candidates: list[Path] = []
    if os.name == "nt":
        base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL"
        if base.is_dir():
            candidates.extend(base.glob("*/bin/pg_dump.exe"))
    for candidate in sorted(candidates, reverse=True):
        if candidate.is_file():
            return str(candidate)
    return None


def dump_database(dsn: str, backup_file: Path) -> Path:
    pg_dump = find_pg_dump()
    if not pg_dump:
        raise RuntimeError("pg_dump was not found; install PostgreSQL client tools or pass a backup path")
    parsed = urlparse(dsn)
    env = dict(os.environ)
    if parsed.password:
        env["PGPASSWORD"] = parsed.password
    args = [
        pg_dump, "--format=custom", "--file", str(backup_file),
        "--host", parsed.hostname or "127.0.0.1",
        "--port", str(parsed.port or 5432),
        "--username", parsed.username or "",
        parsed.path.lstrip("/"),
    ]
    backup_file.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(args, env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return backup_file


def _record_conflicts(conn: psycopg.Connection, archive_schema: str) -> None:
    a = _schema(conn, archive_schema)
    with conn.cursor() as cur:
        for dataset, table in (("history", "history_messages"), ("live", "live_messages")):
            for field_name in ("text", "edited_at", "published_at"):
                expr = (
                    "x.{f}::text, a.{f}::text".format(f=field_name)
                    if field_name != "text" else "x.text, a.text"
                )
                cur.execute(
                    f"""
                    INSERT INTO archive_migration_conflicts
                        (dataset, channel_id, message_id, field, existing_value, archive_value)
                    SELECT %s, x.channel_id, x.message_id, %s, {expr}
                    FROM {table} x
                    JOIN {a}.messages a ON a.channel_id=x.channel_id AND a.message_id=x.message_id
                    WHERE x.{field_name} IS DISTINCT FROM a.{field_name}
                    ON CONFLICT (dataset, channel_id, message_id, field) DO NOTHING
                    """,
                    (dataset, field_name),
                )


def apply_consolidation(conn: psycopg.Connection, archive_schema: str = "history_archive") -> MigrationReport:
    """Apply consolidation in the current transaction; caller commits/rolls back."""
    a = _schema(conn, archive_schema)
    report = build_plan(conn, archive_schema)
    if report.verification_errors:
        raise MigrationVerificationError(
            "archive coverage is not verified: " + "; ".join(report.verification_errors[:10])
        )
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS archive_migration_conflicts (
                id BIGSERIAL PRIMARY KEY,
                dataset TEXT NOT NULL,
                channel_id BIGINT NOT NULL,
                message_id BIGINT NOT NULL,
                field TEXT NOT NULL,
                existing_value TEXT,
                archive_value TEXT,
                detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (dataset, channel_id, message_id, field)
            )""")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS archive_migration_moved_live (
                channel_id BIGINT NOT NULL, message_id BIGINT NOT NULL, text TEXT,
                published_at TIMESTAMPTZ, received_at TIMESTAMPTZ,
                edited_at TIMESTAMPTZ, deleted_at TIMESTAMPTZ,
                is_forwarded BOOLEAN NOT NULL DEFAULT FALSE,
                origin TEXT, moved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (channel_id, message_id)
            )""")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS archive_migration_verification (
                channel_id BIGINT PRIMARY KEY, messages BIGINT NOT NULL,
                oldest_id BIGINT, newest_id BIGINT, details JSONB,
                verified_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )""")
        _record_conflicts(conn, archive_schema)

        # 1) History snapshot from the verified archive (pre-boundary only).
        cur.execute(f"""
            INSERT INTO history_messages
                (channel_id, message_id, text, published_at, received_at, edited_at,
                 origin, is_forwarded)
            SELECT a.channel_id, a.message_id, a.text, a.published_at, a.archived_at,
                   a.edited_at, 'archive_full', a.is_forwarded
            FROM {a}.messages a JOIN recovery_state r USING (channel_id)
            WHERE r.live_started_at IS NOT NULL AND a.published_at < r.live_started_at
            ON CONFLICT (channel_id, message_id) DO NOTHING""")

        # 2) Live boundary violations: preserve their evidence, move to history.
        cur.execute("""
            INSERT INTO archive_migration_moved_live
                (channel_id, message_id, text, published_at, received_at, edited_at,
                 deleted_at, is_forwarded, origin)
            SELECT l.channel_id, l.message_id, l.text, l.published_at, l.received_at,
                   l.edited_at, l.deleted_at, l.is_forwarded, l.origin
            FROM live_messages l JOIN recovery_state r USING (channel_id)
            WHERE r.live_started_at IS NOT NULL AND l.published_at < r.live_started_at
            ON CONFLICT (channel_id, message_id) DO NOTHING""")
        cur.execute("""
            INSERT INTO history_messages
                (channel_id, message_id, text, published_at, received_at, edited_at,
                 origin, is_forwarded)
            SELECT l.channel_id, l.message_id, l.text, l.published_at, l.received_at,
                   l.edited_at, 'live_boundary_fix', l.is_forwarded
            FROM live_messages l JOIN recovery_state r USING (channel_id)
            WHERE r.live_started_at IS NOT NULL AND l.published_at < r.live_started_at
            ON CONFLICT (channel_id, message_id) DO NOTHING""")
        cur.execute("""
            INSERT INTO history_signals
                (channel_id, message_id, symbol, side, entry_type, entries, entry_note,
                 stop_loss, stop_note, extra_stops, targets, target_note, leverage,
                 confidence, warnings, source_text, published_at, parser_version,
                 extracted_at, base_asset, quote_asset, market_type, asset_class,
                 exchange, instrument_key, signal_available_at)
            SELECT s.channel_id, s.message_id, s.symbol, s.side, s.entry_type, s.entries,
                   s.entry_note, s.stop_loss, s.stop_note, s.extra_stops, s.targets,
                   s.target_note, s.leverage, s.confidence, s.warnings, s.source_text,
                   s.published_at, s.parser_version, s.extracted_at, s.base_asset,
                   s.quote_asset, s.market_type, s.asset_class, s.exchange,
                   s.instrument_key, COALESCE(h.edited_at, h.published_at)
            FROM live_signals s
            JOIN recovery_state r ON r.channel_id=s.channel_id
            LEFT JOIN history_messages h ON h.channel_id=s.channel_id AND h.message_id=s.message_id
            WHERE r.live_started_at IS NOT NULL AND s.published_at < r.live_started_at
            ON CONFLICT (channel_id, message_id) DO NOTHING""")
        cur.execute("""
            DELETE FROM live_signals s USING recovery_state r
            WHERE r.channel_id=s.channel_id AND r.live_started_at IS NOT NULL
              AND s.published_at < r.live_started_at""")
        cur.execute("""
            DELETE FROM live_messages l USING recovery_state r
            WHERE r.channel_id=l.channel_id AND r.live_started_at IS NOT NULL
              AND l.published_at < r.live_started_at""")

        # 3) Archive records published at/after the boundary belong to LIVE.
        cur.execute(f"""
            INSERT INTO live_messages
                (channel_id, message_id, text, published_at, received_at, edited_at,
                 is_forwarded, origin)
            SELECT a.channel_id, a.message_id, a.text, a.published_at, a.archived_at,
                   a.edited_at, a.is_forwarded, 'archive_recovered'
            FROM {a}.messages a JOIN recovery_state r USING (channel_id)
            LEFT JOIN live_messages l ON l.channel_id=a.channel_id AND l.message_id=a.message_id
            WHERE r.live_started_at IS NOT NULL AND a.published_at >= r.live_started_at
              AND l.message_id IS NULL
            ON CONFLICT (channel_id, message_id) DO NOTHING""")

        # 4) Signals: pre-boundary archive signals -> history; newly recovered
        #    post-boundary signals -> live with recovery provenance.
        cur.execute(f"""
            INSERT INTO history_signals
                (channel_id, message_id, symbol, side, entry_type, entries, entry_note,
                 stop_loss, stop_note, extra_stops, targets, target_note, leverage,
                 confidence, warnings, source_text, published_at, parser_version,
                 extracted_at, signal_available_at)
            SELECT s.channel_id, s.message_id, s.symbol, s.side, s.entry_type, s.entries,
                   s.entry_note, s.stop_loss, s.stop_note, s.extra_stops, s.targets,
                   s.target_note, s.leverage, s.confidence, s.warnings, s.source_text,
                   s.published_at, s.parser_version, s.extracted_at,
                   COALESCE(m.edited_at, m.published_at)
            FROM {a}.signals s
            JOIN {a}.messages m USING (channel_id, message_id)
            JOIN recovery_state r USING (channel_id)
            WHERE r.live_started_at IS NOT NULL AND m.published_at < r.live_started_at
              AND m.is_forwarded = FALSE
            ON CONFLICT (channel_id, message_id) DO NOTHING""")
        cur.execute(f"""
            INSERT INTO live_signals
                (channel_id, message_id, symbol, side, entry_type, entries, entry_note,
                 stop_loss, stop_note, extra_stops, targets, target_note, leverage,
                 confidence, warnings, source_text, published_at, parser_version,
                 extracted_at, signal_available_at, signal_origin)
            SELECT s.channel_id, s.message_id, s.symbol, s.side, s.entry_type, s.entries,
                   s.entry_note, s.stop_loss, s.stop_note, s.extra_stops, s.targets,
                   s.target_note, s.leverage, s.confidence, s.warnings, s.source_text,
                   s.published_at, s.parser_version, s.extracted_at, m.archived_at,
                   'archive_recovered'
            FROM {a}.signals s
            JOIN {a}.messages m USING (channel_id, message_id)
            JOIN recovery_state r USING (channel_id)
            JOIN live_messages l ON l.channel_id=m.channel_id AND l.message_id=m.message_id
            WHERE r.live_started_at IS NOT NULL AND m.published_at >= r.live_started_at
              AND m.is_forwarded = FALSE AND l.origin = 'archive_recovered'
            ON CONFLICT (channel_id, message_id) DO NOTHING""")

        # 5) Verified checkpoint state from archive coverage, not just min/max ids.
        _verified, _errors, details = verify_archive_coverage(conn, archive_schema)
        for item in details:
            cur.execute(
                """INSERT INTO archive_migration_verification
                       (channel_id, messages, oldest_id, newest_id, details)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (channel_id) DO UPDATE SET
                       messages=EXCLUDED.messages, oldest_id=EXCLUDED.oldest_id,
                       newest_id=EXCLUDED.newest_id, details=EXCLUDED.details,
                       verified_at=now()""",
                (item["channel_id"], item["messages"], item["oldest_id"],
                 item["newest_id"], Jsonb(item)),
            )
            if not item["verified"]:
                continue
            cur.execute(
                """SELECT min(message_id), max(message_id), count(*) FROM history_messages
                   WHERE channel_id=%s""",
                (item["channel_id"],),
            )
            mn, mx, cnt = cur.fetchone()
            if cnt:
                cur.execute(
                    """INSERT INTO history_sync_state
                           (channel_id, oldest_collected_id, newest_collected_id,
                            total_collected, last_synced_at, status, last_error)
                       VALUES (%s, %s, %s, %s, now(), 'complete', NULL)
                       ON CONFLICT (channel_id) DO UPDATE SET
                           oldest_collected_id=EXCLUDED.oldest_collected_id,
                           newest_collected_id=EXCLUDED.newest_collected_id,
                           total_collected=EXCLUDED.total_collected,
                           last_synced_at=now(), status='complete', last_error=NULL""",
                    (item["channel_id"], mn, mx, cnt),
                )

        # 6) Post-apply integrity checks.
        report.history_messages_after = _count(cur, "SELECT count(*) FROM history_messages")
        report.history_signals_after = _count(cur, "SELECT count(*) FROM history_signals")
        report.live_messages_after = _count(cur, "SELECT count(*) FROM live_messages")
        report.live_signals_after = _count(cur, "SELECT count(*) FROM live_signals")
        report.orphan_signals = (
            _count(cur, """SELECT count(*) FROM history_signals s LEFT JOIN history_messages m
                USING (channel_id, message_id) WHERE m.message_id IS NULL""")
            + _count(cur, """SELECT count(*) FROM live_signals s LEFT JOIN live_messages m
                USING (channel_id, message_id) WHERE m.message_id IS NULL""")
        )
        remaining_pre = _count(cur, f"""
            SELECT count(*) FROM {a}.messages a JOIN recovery_state r USING (channel_id)
            LEFT JOIN history_messages h ON h.channel_id=a.channel_id AND h.message_id=a.message_id
            WHERE r.live_started_at IS NOT NULL AND a.published_at < r.live_started_at
              AND h.message_id IS NULL""")
        remaining_post = _count(cur, f"""
            SELECT count(*) FROM {a}.messages a JOIN recovery_state r USING (channel_id)
            LEFT JOIN live_messages l ON l.channel_id=a.channel_id AND l.message_id=a.message_id
            WHERE r.live_started_at IS NOT NULL AND a.published_at >= r.live_started_at
              AND l.message_id IS NULL""")
        remaining_live_pre = _count(cur, """
            SELECT count(*) FROM live_messages l JOIN recovery_state r USING (channel_id)
            WHERE r.live_started_at IS NOT NULL AND l.published_at < r.live_started_at""")
        if report.orphan_signals or remaining_pre or remaining_post or remaining_live_pre:
            raise MigrationVerificationError(
                f"post-apply integrity failed: orphans={report.orphan_signals}, "
                f"missing_history={remaining_pre}, missing_live={remaining_post}, "
                f"live_preboundary={remaining_live_pre}"
            )
        report.applied = True
    return report
