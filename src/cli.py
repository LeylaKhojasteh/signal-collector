"""Command line interface for Signal Collector (read-only, never sends messages).

All CLI output is plain ASCII English so it renders correctly in Windows cmd/PowerShell.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import psycopg

from src.collectors import live as tg_live
from src.collectors import telegram as tg
from src.collectors.history import CollectResult, collect_history
from src.config import ConfigError, Settings
from src.database import bootstrap as db_bootstrap
from src.database import migration as db_migration
from src.database.postgres import Database
from src.sources import active_sources_from_channels_md
from src.extraction.dedupe import DedupeStats, dedupe_signals
from src.extraction.pipeline import (
    PARSER_VERSION,
    ExtractionStats,
    extract_history_signals,
    extract_live_signals,
)


def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return "-"
    if value.tzinfo is not None:
        return value.strftime("%Y-%m-%d %H:%M UTC")
    return value.strftime("%Y-%m-%d %H:%M")


def _fmt_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} GB"


def format_probe_result(result: tg.ProbeResult) -> str:
    """Human readable report of a probe result (no message content)."""
    lines = [f"Source: {result.source}",
             f"  Access: {'yes' if result.accessible else 'no'}"]
    if result.accessible:
        count = result.approx_message_count
        if count is None:
            count_txt = "unknown"
        elif result.count_is_lower_bound:
            count_txt = f">={count} (capped scan)"
        else:
            count_txt = str(count)
        lines.append(f"  Approx messages: {count_txt}")
        lines.append(f"  Newest message: {_fmt_dt(result.newest_message_at)}")
        lines.append(f"  Oldest message: {_fmt_dt(result.oldest_message_at)}")
    if result.error:
        lines.append(f"  Error: {result.error}")
    return "\n".join(lines)


def format_collect_result(result: CollectResult) -> str:
    """Summary of one collect-history run (no message content)."""
    lines = [
        f"Source: {result.source} | Channel: {result.title or '-'} (id: {result.channel_id or '-'})",
        f"  Status: {result.status} | complete: {result.complete} | fetched: {result.fetched}"
        f" | new stored: {result.inserted} | duplicates skipped: {result.skipped_existing}"
        f" | forwarded: {result.skipped_forwarded} | skipped as live: {result.skipped_live}",
        f"  Message id range: {result.oldest_stored_id or '-'}..{result.newest_stored_id or '-'}"
        f" | resumed from: {result.resumed_from_id or '-'} | total in db: {result.total_in_db}",
        f"  Duration: {result.duration_s}s",
    ]
    if result.error:
        lines.append(f"  Error: {result.error}")
    return "\n".join(lines)


def format_db_totals(totals: dict[str, Any]) -> str:
    history = totals.get("history_signals", 0)
    live_rows = totals.get("live_signals", 0)
    lines = [
        f"Separated data: live={totals.get('live_messages', 0)} | history={totals.get('history_messages', 0)}"
        f" | live events={totals.get('live_events', 0)} | differences={totals.get('history_differences', 0)}",
        f"History signals: accepted={history}"
        f" | canonical_only={totals.get('canonical_history_signals', history)}"
        f" | exact_dedup={totals.get('exact_dedup_history_signals', totals.get('unique_history_signals', history))}"
        f" | exact_duplicates={totals.get('exact_dup_history_signals', 0)}"
        f" | near_similarity_kept={totals.get('near_history_signals', 0)}",
        f"Live signals: original_rows={live_rows}"
        f" | current_accepted={totals.get('live_accepted_signals', live_rows)}"
        f" | excluded_unresolved_symbol_conflict={totals.get('live_excluded_signals', 0)}"
        f" | rejected={totals.get('live_rejected_signals', 0)}"
        f" | deleted={totals.get('live_deleted_signals', 0)}"
        f" | canonical_only={totals.get('canonical_live_signals', 0)}"
        f" | exact_dedup={totals.get('exact_dedup_live_signals', totals.get('unique_live_signals', live_rows))}"
        f" | exact_duplicates={totals.get('exact_dup_live_signals', 0)}"
        f" | near_similarity_kept={totals.get('near_live_signals', 0)}",
        f"Database: {totals['sources']} sources | total size: {_fmt_bytes(totals['db_size_bytes'])}",
    ]
    table_sizes = totals.get("table_sizes_bytes") or {}
    if table_sizes:
        parts = ", ".join(f"{name}: {_fmt_bytes(size)}" for name, size in sorted(table_sizes.items()))
        lines.append(f"  Table sizes: {parts}")
    return "\n".join(lines)


def format_live_summary(stats: tg_live.LiveStats) -> str:
    """ASCII summary of a live listen session (no message content)."""
    duration = "-"
    if stats.ended_at is not None:
        duration = f"{(stats.ended_at - stats.started_at).total_seconds():.1f}s"
    lat = stats.latency_summary()
    phases = ", ".join(f"{k}={v}" for k, v in sorted(stats.reconcile_phase_recovered.items())) or "none"
    api_types = ", ".join(f"{k}={v}" for k, v in sorted(stats.api_requests_by_type.items())) or "none"
    lines = [
        f"Live listen summary: duration={duration}",
        f"  Live delivery: new={stats.new_messages} | edited={stats.edited_messages}"
        f" | deleted_events={stats.deleted_events} (marked={stats.deleted_messages_marked})"
        f" | live_duplicates={stats.duplicates_skipped} | ignored_non_allowed={stats.ignored_events}"
        f" | forwarded_skipped={stats.forwarded_skipped}",
        ("  Live receive latency: count=0 (no live new events)"
         if lat["count"] == 0 else
         f"  Live receive latency: count={lat['count']} min={lat['min_s']}s"
         f" avg={lat['avg_s']}s max={lat['max_s']}s"),
        f"  History reconciliation: runs={stats.reconcile_runs} | new={stats.reconcile_new}"
        f" | live_recovered={stats.reconcile_live_new}"
        f" | edits={stats.reconcile_edits} | duplicates={stats.reconcile_duplicates}"
        f" | truncated={stats.reconcile_truncated}"
        f" | errors={stats.reconcile_errors} | by_phase({phases})",
        f"  Missed during session recovered by reconciliation: {stats.missed_recovered}"
        f" | live_deleted_on_reconnect={stats.missed_deleted}"
        f" | routed_to_history={stats.routed_history} | interrupted={stats.interrupted}",
        f"  Native catch_up calls: {stats.native_catch_up_calls} | reconnects={stats.reconnects}"
        f" | inactive_connection_seen={stats.disconnected_events}",
        f"  API requests: total={stats.api_requests_total} | reconcile={stats.api_requests_reconcile}"
        f" | by_type({api_types})",
        "  Reconciliation covers existing messages/edits; deletions are detected only"
        " for known live ids inside the scanned range.",
    ]
    if stats.membership:
        lines.append("  Membership: " + ", ".join(f"{k}={v}" for k, v in sorted(stats.membership.items())))
    if any(v != "member" for v in stats.membership.values()):
        lines.append("  Note: Telegram only delivers live channel updates to members; "
                     "no auto-join was performed.")
    if stats.errors:
        shown = "; ".join(stats.errors[:5])
        suffix = " ..." if len(stats.errors) > 5 else ""
        lines.append(f"  Errors ({len(stats.errors)}): {shown}{suffix}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="signal-collector",
        description="Signal Collector - Telegram MTProto collector (read-only)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="Local interactive Telegram login (creates the project session)")
    sub.add_parser("check", help="Check MTProto connection and session status")
    probe = sub.add_parser("probe-history", help="Probe accessible history of allowed sources")
    probe.add_argument("--source", action="append", default=None,
                       help="Source (username or numeric id); repeatable. Default: active channels in channels.md")
    init = sub.add_parser(
        "db-init",
        help="Create the dedicated PostgreSQL role/database and write DATABASE_URL to .env "
             "(superuser password is prompted locally, never displayed)",
    )
    init.add_argument("--host", default="127.0.0.1")
    init.add_argument("--port", type=int, default=5432)
    init.add_argument("--admin-user", default="postgres")
    sub.add_parser("db-stats", help="Show database counts and sizes")
    extract = sub.add_parser(
        "extract-signals",
        help="Extract complete signals from stored history/live messages into signal tables",
    )
    extract.add_argument("--kind", choices=("history", "live", "all"), default="all")
    extract.add_argument("--channel-id", type=int, default=None)
    extract.add_argument("--dry-run", action="store_true",
                         help="Preview newly accepted, corrected and rejected signals without writing")
    extract.add_argument("--force", action="store_true",
                         help="Re-process messages even if this parser version already processed them")
    extract.add_argument("--batch-size", type=int, default=500,
                         help="Messages processed per committed batch (default: 500)")
    dedupe = sub.add_parser(
        "dedupe-signals",
        help="Mark copied/duplicate signals and refresh the unique signal views",
    )
    dedupe.add_argument("--kind", choices=("history", "live", "all"), default="all")
    dedupe.add_argument("--dry-run", action="store_true",
                        help="Report duplicates without updating the database")
    migrate = sub.add_parser(
        "migrate-archive",
        help="Consolidate legacy history_archive into history/live (dry-run by default)",
    )
    migrate.add_argument("--apply", action="store_true",
                         help="Apply the migration (requires backup; refuses if session is in use)")
    migrate.add_argument("--dry-run", action="store_true",
                         help="Report planned changes without writing (default)")
    migrate.add_argument("--backup-file", default=None,
                         help="pg_dump custom-format backup path for --apply")
    collect = sub.add_parser("collect-history", help="Collect and store message history in PostgreSQL")
    collect.add_argument("--source", action="append", default=None,
                         help="Source (username or numeric id); repeatable. Default: active channels in channels.md")
    collect.add_argument("--limit", type=int, default=None,
                         help="Max messages per source for this run (default: COLLECT_HISTORY_LIMIT=1000)")
    collect.add_argument("--full", action="store_true",
                         help="Collect all accessible history before live_started_at (ignore --limit)")
    listen = sub.add_parser(
        "listen",
        help="Listen for live NewMessage/MessageEdited/MessageDeleted events for allowed sources",
    )
    listen.add_argument("--source", action="append", default=None,
                        help="Source (username or numeric id); repeatable. Default: active channels in channels.md")
    listen.add_argument("--duration", type=int, default=None,
                        help="Seconds to listen (default: LIVE_LISTEN_SECONDS=60; 0 = until Ctrl+C)")
    return parser


async def _run_collect_history(args: argparse.Namespace, settings: Settings, client: Any) -> int:
    sources: tuple[str | int, ...] = (
        tuple(args.source) if args.source else tuple(active_sources_from_channels_md())
    )
    if not sources:
        print("No active sources defined (channels.md or --source).")
        return 4
    full = bool(getattr(args, "full", False))
    limit = None if full else (args.limit if args.limit is not None else settings.collect_history_limit)
    if limit is not None and limit <= 0:
        print("--limit must be greater than zero.")
        return 2
    try:
        dsn = settings.require_database_url()
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 2
    db = Database(dsn)
    try:
        db.connect()
        db.ensure_schema()
    except Exception as exc:  # noqa: BLE001 - report DB connection errors cleanly
        print(f"PostgreSQL connection error: {tg.describe_error(exc)}")
        return 2
    results: list[CollectResult] = []
    extraction_failures = 0
    try:
        for idx, source in enumerate(sources):
            result = await collect_history(
                client, db, source, limit=limit, settings=settings, full=full
            )
            results.append(result)
            print(format_collect_result(result), flush=True)
            if result.channel_id is not None:
                try:
                    sig_stats = extract_history_signals(db, channel_id=int(result.channel_id))
                    db.commit()
                    print(format_extraction_stats("history", sig_stats), flush=True)
                except Exception as exc:  # noqa: BLE001 - extraction must not hide collection result
                    extraction_failures += 1
                    db.rollback()
                    print(f"  (signal extraction failed: {tg.describe_error(exc)})", flush=True)
            if idx < len(sources) - 1 and settings.probe_delay_seconds > 0:
                await asyncio.sleep(settings.probe_delay_seconds)
        try:
            print(format_db_totals(db.totals()))
        except Exception as exc:  # noqa: BLE001 - stats are best effort
            print(f"  (database stats unavailable: {tg.describe_error(exc)})")
    finally:
        db.close()
    ok = all(r.status in ("complete", "already_complete") for r in results)
    return 0 if ok and extraction_failures == 0 else 1


async def _run_listen(args: argparse.Namespace, settings: Settings, client: Any) -> int:
    sources: tuple[str | int, ...] = (
        tuple(args.source) if args.source else tuple(active_sources_from_channels_md())
    )
    if not sources:
        print("No active sources defined (channels.md or --source).")
        return 4
    duration = args.duration if args.duration is not None else settings.live_listen_seconds
    if duration < 0:
        print("--duration must be >= 0 (0 = until Ctrl+C).")
        return 2
    try:
        dsn = settings.require_database_url()
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 2
    db = Database(dsn)
    try:
        db.connect()
        db.ensure_schema()
    except Exception as exc:  # noqa: BLE001 - report DB connection errors cleanly
        print(f"PostgreSQL connection error: {tg.describe_error(exc)}")
        return 2
    stats: tg_live.LiveStats | None = None
    try:
        print(f"Live listen: sources={len(sources)} duration="
              f"{'until Ctrl+C' if duration == 0 else str(duration) + 's'}", flush=True)
        stats = await tg_live.run_live_listen(
            client, db, sources, settings=settings, duration=float(duration),
            print_fn=lambda *a, **k: print(*a, **k, flush=True),
        )
        print(format_live_summary(stats))
        try:
            print(format_db_totals(db.totals()))
        except Exception as exc:  # noqa: BLE001 - stats are best effort
            print(f"  (database stats unavailable: {tg.describe_error(exc)})")
    finally:
        db.close()
    if stats is not None and stats.interrupted:
        return 130
    return 0 if (
        stats is not None and not stats.errors and stats.reconcile_truncated == 0
    ) else 1


def _run_db_init(args: argparse.Namespace) -> int:
    print("Signal Collector dedicated role/database setup (superuser password is read locally, never displayed)")
    admin_user = input(f"Superuser name [{args.admin_user}]: ").strip() or args.admin_user
    try:
        admin_password = getpass.getpass(f"Password for {admin_user}: ")
    except (EOFError, KeyboardInterrupt):
        print("Cancelled.")
        return 130
    if not admin_password:
        print("No password entered; cancelled.")
        return 2
    try:
        result = db_bootstrap.init_project_database(
            host=args.host, port=args.port, admin_user=admin_user, admin_password=admin_password
        )
    except Exception as exc:  # noqa: BLE001 - clean failure message
        print(f"Database setup failed: {tg.describe_error(exc)}")
        return 2
    print(f"  Role '{result.role_name}': {'created' if result.role_created else 'existed already; password rotated'}")
    print(f"  Database '{result.database_name}' on {result.host}:{result.port}: "
          f"{'created' if result.database_created else 'existed already'}")
    print("  Collector tables: ready")
    print("  DATABASE_URL saved to project .env (value not shown)")
    return 0


def _run_extract_signals(args: argparse.Namespace, settings: Settings) -> int:
    try:
        dsn = settings.require_database_url()
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 2
    if args.batch_size <= 0:
        print("--batch-size must be greater than zero.")
        return 2
    db = Database(dsn)
    try:
        db.connect()
        db.ensure_schema()
        kinds = ("history", "live") if args.kind == "all" else (args.kind,)
        mode = "DRY-RUN" if args.dry_run else "APPLY"
        print(f"Parser version {PARSER_VERSION} extraction ({mode})")
        for kind in kinds:
            if kind == "history":
                stats = extract_history_signals(
                    db, channel_id=args.channel_id, dry_run=args.dry_run,
                    force=args.force, batch_size=args.batch_size,
                )
            else:
                stats = extract_live_signals(
                    db, channel_id=args.channel_id, dry_run=args.dry_run,
                    force=args.force, batch_size=args.batch_size,
                )
            if not args.dry_run:
                db.commit()
            print(format_extraction_stats(kind, stats))
        print(format_db_totals(db.totals()))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print(f"Database error: {tg.describe_error(exc)}")
        return 2
    finally:
        db.close()
    return 0


def format_extraction_stats(kind: str, stats: ExtractionStats) -> str:
    return (
        f"Signals extracted ({kind}): scanned={stats.scanned} | accepted={stats.signals}"
        f" | newly_accepted={stats.newly_accepted} | inserted={stats.inserted}"
        f" | corrected={stats.updated} | newly_rejected={stats.newly_rejected}"
        f" | removed={stats.removed} | unchanged={stats.unchanged}"
        f" | incomplete={stats.incomplete} | non_signal={stats.non_signal}"
    )


def format_dedupe_stats(kind: str, stats: DedupeStats) -> str:
    return (
        f"Duplicate signals ({kind}): scanned={stats.scanned} | groups={stats.groups}"
        f" | duplicates={stats.duplicates}"
    )


def _run_dedupe_signals(args: argparse.Namespace, settings: Settings) -> int:
    try:
        dsn = settings.require_database_url()
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 2
    db = Database(dsn)
    try:
        db.connect()
        db.ensure_schema()
        kinds = ("history", "live") if args.kind == "all" else (args.kind,)
        for kind in kinds:
            stats = dedupe_signals(db, kind=kind, apply=not args.dry_run)
            print(format_dedupe_stats(kind, stats))
            if not args.dry_run:
                db.commit()
        if not args.dry_run:
            print(format_db_totals(db.totals()))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print(f"Database error: {tg.describe_error(exc)}")
        return 2
    finally:
        db.close()
    return 0


def format_migration_report(report: db_migration.MigrationReport) -> str:
    lines = [
        f"Archive consolidation ({'APPLIED' if report.applied else 'DRY-RUN'}) "
        f"schema={report.archive_schema}",
        f"  Coverage verification: verified_channels={report.verified_channels}"
        f" | errors={len(report.verification_errors)}",
        f"  Archive totals: messages={report.archive_messages} | signals={report.archive_signals}"
        f" | pre_boundary={report.pre_boundary_messages}"
        f" | post_boundary={report.post_boundary_messages}",
        f"  Current tables: history_messages={report.existing_history_messages}"
        f" | live_messages={report.existing_live_messages}",
        f"  Planned history messages insert={report.history_messages_to_insert}"
        f" | planned live messages insert={report.live_messages_to_insert}",
        f"  Live->history boundary moves: messages={report.live_messages_preboundary_to_move}"
        f" | signals={report.live_signals_preboundary_to_move}",
        f"  Planned signals: history insert={report.history_signals_to_insert}"
        f" | live insert={report.live_signals_to_insert}",
        f"  Conflicts preserved: history_rows={report.conflicts_history_rows}"
        f" | live_rows={report.conflicts_live_rows}"
        f" | conflicting_fields={report.conflict_fields}",
    ]
    if report.verification_errors:
        lines.append("  Verification errors: " + "; ".join(report.verification_errors[:10]))
    if report.applied:
        lines.append(
            f"  After: history_messages={report.history_messages_after}"
            f" | history_signals={report.history_signals_after}"
            f" | live_messages={report.live_messages_after}"
            f" | live_signals={report.live_signals_after}"
            f" | orphan_signals={report.orphan_signals}"
        )
    if report.backup_file:
        lines.append(f"  Backup: {report.backup_file}")
    return "\n".join(lines)


def _run_migrate_archive(args: argparse.Namespace, settings: Settings) -> int:
    apply = bool(args.apply)
    if apply and args.dry_run:
        print("Use either --dry-run or --apply, not both.")
        return 2
    try:
        dsn = settings.require_database_url()
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 2
    lock = None
    if apply:
        lock = tg.SessionLock(settings.session_path)
        try:
            lock.acquire()
        except tg.SessionLockError as exc:
            print(f"Refusing to migrate while a collector may be active: {exc}")
            return 2
    try:
        if not apply:
            conn = psycopg.connect(dsn, connect_timeout=10)
            try:
                conn.read_only = True
                report = db_migration.build_plan(conn, "history_archive")
                print(format_migration_report(report))
            finally:
                conn.rollback()
                conn.close()
            return 0 if not report.verification_errors else 1

        backup_path = Path(args.backup_file) if args.backup_file else (
            Path(__file__).resolve().parent.parent / "backups"
            / f"pre_archive_consolidation_{datetime.now().strftime('%Y%m%d_%H%M%S')}.dump"
        )
        try:
            db_migration.dump_database(dsn, backup_path)
        except Exception as exc:  # noqa: BLE001
            print(f"Backup failed; migration not started: {tg.describe_error(exc)}")
            return 2
        print(f"Backup created: {backup_path}")
        db = Database(dsn)
        try:
            db.connect()
            db.ensure_schema()
            db.commit()
        finally:
            db.close()
        conn = psycopg.connect(dsn, connect_timeout=10)
        try:
            report = db_migration.apply_consolidation(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        report.backup_file = str(backup_path)
        print(format_migration_report(report))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"Migration failed: {tg.describe_error(exc)}")
        return 2
    finally:
        if lock is not None:
            lock.release()


def _run_db_stats(settings: Settings) -> int:
    try:
        dsn = settings.require_database_url()
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 2
    db = Database(dsn)
    try:
        db.connect()
        db.ensure_schema()
        totals = db.totals()
        print(format_db_totals(totals))
        for src in db.list_sources():
            stats = db.history_stats(src["channel_id"])
            name = f"@{src['username']}" if src["username"] else str(src["channel_id"])
            print(f"  {name} (id {src['channel_id']}): {stats['count']} history messages"
                  f" | ids: {stats['min_message_id']}..{stats['max_message_id']}"
                  f" | range: {_fmt_dt(stats['min_published_at'])} -> {_fmt_dt(stats['max_published_at'])}")
    except Exception as exc:  # noqa: BLE001
        print(f"PostgreSQL connection error: {tg.describe_error(exc)}")
        return 2
    finally:
        db.close()
    return 0


async def _run(args: argparse.Namespace, settings: Settings) -> int:
    lock = tg.SessionLock(settings.session_path)
    try:
        lock.acquire()
    except tg.SessionLockError as exc:
        print(f"Session lock error: {exc}")
        return 2
    client = None
    try:
        # Never let Telethon dispatch recovered updates before handlers are registered.
        client = tg.build_client(settings, catch_up=False)
        try:
            await client.connect()
        except Exception as exc:  # noqa: BLE001 - report connection failure cleanly
            print(f"Telegram connection error: {tg.describe_error(exc)}")
            return 2
        return await _run_with_client(args, settings, client)
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
        lock.release()


async def _run_with_client(args: argparse.Namespace, settings: Settings, client: Any) -> int:
    try:
        status = await tg.connection_status(client)
        if args.command == "login":
            me = await tg.interactive_login(client, settings.phone)
            print("Login successful")
            if me is not None:
                print(f"  Account: {getattr(me, 'username', None) or getattr(me, 'first_name', '')}"
                      f" (id: {getattr(me, 'id', '-')})")
            print(f"  Session: {settings.session_path.name}")
            return 0

        if not status["authorized"]:
            print("Connected, but the session is not authorized yet.")
            print("Run this command first:  python -m src.cli login")
            return 3

        if args.command == "check":
            print("MTProto connection: OK")
            print("Session: authorized")
            print(f"  Account: {status['username'] or '-'} (id: {status['user_id'] or '-'})")
            return 0

        if args.command == "probe-history":
            sources: tuple[str | int, ...] = (
                tuple(args.source) if args.source else tuple(active_sources_from_channels_md())
            )
            if not sources:
                print("No active sources defined (channels.md or --source).")
                return 4
            results = await tg.probe_sources(client, sources, settings)
            for result in results:
                print(format_probe_result(result))
            return 0 if all(r.accessible for r in results) else 1

        if args.command == "collect-history":
            return await _run_collect_history(args, settings, client)

        if args.command == "listen":
            return await _run_listen(args, settings, client)

        return 1
    except KeyboardInterrupt:
        print("Cancelled.")
        return 130


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "db-init":
        return _run_db_init(args)
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 2
    if args.command == "db-stats":
        return _run_db_stats(settings)
    if args.command == "extract-signals":
        return _run_extract_signals(args, settings)
    if args.command == "dedupe-signals":
        return _run_dedupe_signals(args, settings)
    if args.command == "migrate-archive":
        return _run_migrate_archive(args, settings)
    try:
        return asyncio.run(_run(args, settings))
    except KeyboardInterrupt:
        print("Cancelled.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
