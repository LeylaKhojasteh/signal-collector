"""Command line interface for Signal Collector (read-only, never sends messages).

All CLI output is plain ASCII English so it renders correctly in Windows cmd/PowerShell.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from datetime import datetime
from typing import Any, Sequence

from src.collectors import live as tg_live
from src.collectors import telegram as tg
from src.collectors.archive_history import (
    ArchiveCollectResult,
    active_sources_from_channels_md,
    collect_archive_channel,
)
from src.collectors.history import CollectResult, collect_history
from src.config import ConfigError, Settings
from src.database import bootstrap as db_bootstrap
from src.database.history_archive import HistoryArchive
from src.database.postgres import Database
from src.extraction.dedupe import DedupeStats, dedupe_signals
from src.extraction.pipeline import (
    ExtractionStats,
    extract_archive_signals,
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
        f"  Status: {'ok' if result.status == 'ok' else 'error'} | fetched: {result.fetched}"
        f" | new stored: {result.inserted} | duplicates skipped: {result.skipped_existing}",
        f"  Message id range: {result.oldest_stored_id or '-'}..{result.newest_stored_id or '-'}"
        f" | resumed from: {result.resumed_from_id or '-'} | total in db: {result.total_in_db}",
        f"  Duration: {result.duration_s}s",
    ]
    if result.error:
        lines.append(f"  Error: {result.error}")
    return "\n".join(lines)


def format_archive_result(result: ArchiveCollectResult) -> str:
    """Summary of one full-history archive run (no message content)."""
    total_txt = result.total_in_archive
    if result.telegram_total is not None:
        total_txt = f"{result.total_in_archive}/{result.telegram_total}"
    lines = [
        f"Source: {result.source} | Channel: {result.title or '-'} (id: {result.channel_id or '-'})",
        f"  Status: {result.status} | fetched: {result.fetched}"
        f" | stored: {result.stored} | pages: {result.pages_fetched}",
        f"  Archive messages: {total_txt}"
        f" | message id range: {result.oldest_id or '-'}..{result.newest_id or '-'}"
        f" | resumed from: {result.resumed_from_id or '-'}",
        f"  Duration: {result.duration_s}s",
    ]
    if result.error:
        lines.append(f"  Error: {result.error}")
    return "\n".join(lines)


def format_archive_totals(totals: dict[str, Any]) -> str:
    return (
        f"Archive totals: messages={totals.get('archive_messages', 0)}"
        f" | signals={totals.get('archive_signals', 0)}"
        f" | complete channels={totals.get('archive_completed_channels', 0)}"
        f"/{totals.get('archive_channels', 0)}"
        f" | telegram total={totals.get('archive_telegram_total', 0)}"
    )


def format_db_totals(totals: dict[str, Any]) -> str:
    lines = [
        f"Separated data: live={totals.get('live_messages', 0)} | history={totals.get('history_messages', 0)}"
        f" | live events={totals.get('live_events', 0)} | differences={totals.get('history_differences', 0)}",
        f"Signals: history={totals.get('history_signals', 0)}"
        f" (unique={totals.get('unique_history_signals', totals.get('history_signals', 0))})"
        f" | live={totals.get('live_signals', 0)}"
        f" (unique={totals.get('unique_live_signals', totals.get('live_signals', 0))})",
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
        f" | errors={stats.reconcile_errors} | by_phase({phases})",
        f"  Missed during session recovered by reconciliation: {stats.missed_recovered}"
        f" | live_deleted_on_reconnect={stats.missed_deleted}",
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
                       help="Source (username or numeric id); repeatable. Default: TELEGRAM_PROBE_SOURCES")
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
    dedupe = sub.add_parser(
        "dedupe-signals",
        help="Mark copied/duplicate signals and refresh the unique signal views",
    )
    dedupe.add_argument("--kind", choices=("history", "live", "all"), default="all")
    dedupe.add_argument("--dry-run", action="store_true",
                        help="Report duplicates without updating the database")
    collect = sub.add_parser("collect-history", help="Collect and store message history in PostgreSQL")
    collect.add_argument("--source", action="append", default=None,
                         help="Source (username or numeric id); repeatable. Default: TELEGRAM_PROBE_SOURCES")
    collect.add_argument("--limit", type=int, default=None,
                         help="Max messages per source for this run (default: COLLECT_HISTORY_LIMIT=1000)")
    archive = sub.add_parser(
        "archive-history",
        help="Collect complete channel history into the separate history_archive schema",
    )
    archive.add_argument("--source", action="append", default=None,
                         help="Source (username or numeric id); repeatable. Default: active channels in channels.md")
    listen = sub.add_parser(
        "listen",
        help="Listen for live NewMessage/MessageEdited/MessageDeleted events for allowed sources",
    )
    listen.add_argument("--source", action="append", default=None,
                        help="Source (username or numeric id); repeatable. Default: TELEGRAM_PROBE_SOURCES")
    listen.add_argument("--duration", type=int, default=None,
                        help="Seconds to listen (default: LIVE_LISTEN_SECONDS=60; 0 = until Ctrl+C)")
    return parser


async def _run_collect_history(args: argparse.Namespace, settings: Settings, client: Any) -> int:
    sources: tuple[str | int, ...] = tuple(args.source) if args.source else settings.probe_sources
    if not sources:
        print("No allowed sources defined (TELEGRAM_PROBE_SOURCES or --source).")
        return 4
    limit = args.limit if args.limit is not None else settings.collect_history_limit
    if limit <= 0:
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
    try:
        for idx, source in enumerate(sources):
            result = await collect_history(client, db, source, limit=limit, settings=settings)
            results.append(result)
            print(format_collect_result(result), flush=True)
            if result.status == "ok" and result.channel_id:
                try:
                    sig_stats = extract_history_signals(db, channel_id=int(result.channel_id))
                    db.commit()
                    print(format_extraction_stats("history", sig_stats), flush=True)
                except Exception as exc:  # noqa: BLE001 - extraction must not hide collection result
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
    return 0 if all(r.status == "ok" for r in results) else 1


async def _run_archive_history(args: argparse.Namespace, settings: Settings, client: Any) -> int:
    sources: list[str | int] = list(args.source) if args.source else active_sources_from_channels_md()
    if not sources:
        sources = list(settings.probe_sources)
    if not sources:
        print("No archive sources defined (channels.md, TELEGRAM_PROBE_SOURCES or --source).")
        return 4
    try:
        dsn = settings.require_database_url()
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 2
    db = HistoryArchive(dsn)
    results: list[ArchiveCollectResult] = []
    try:
        db.connect()
        db.ensure_schema()
    except Exception as exc:  # noqa: BLE001
        print(f"PostgreSQL connection error: {tg.describe_error(exc)}")
        db.close()
        return 2
    try:
        print(f"Archive history: sources={len(sources)}", flush=True)
        for idx, source in enumerate(sources):
            result = await collect_archive_channel(client, db, source, settings=settings)
            results.append(result)
            print(format_archive_result(result), flush=True)
            if result.status == "complete" and result.channel_id:
                try:
                    stats = extract_archive_signals(db, channel_id=int(result.channel_id))
                    db.commit()
                    print(format_extraction_stats("archive", stats), flush=True)
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    print(f"  (archive signal extraction failed: {tg.describe_error(exc)})", flush=True)
            if idx < len(sources) - 1 and settings.probe_delay_seconds > 0:
                await asyncio.sleep(settings.probe_delay_seconds)
        try:
            print(format_archive_totals(db.archive_totals()), flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"  (archive stats unavailable: {tg.describe_error(exc)})", flush=True)
    finally:
        db.close()
    return 0 if all(r.status in ("complete", "already_complete") for r in results) else 1


async def _run_listen(args: argparse.Namespace, settings: Settings, client: Any) -> int:
    sources: tuple[str | int, ...] = tuple(args.source) if args.source else settings.probe_sources
    if not sources:
        print("No allowed sources defined (TELEGRAM_PROBE_SOURCES or --source).")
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
    return 0 if (stats is not None and not stats.errors) else 1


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
    db = Database(dsn)
    try:
        db.connect()
        db.ensure_schema()
        kinds = ("history", "live") if args.kind == "all" else (args.kind,)
        for kind in kinds:
            if kind == "history":
                stats = extract_history_signals(db, channel_id=args.channel_id)
            else:
                stats = extract_live_signals(db, channel_id=args.channel_id)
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
        f"Signals extracted ({kind}): scanned={stats.scanned} | signals={stats.signals}"
        f" | inserted={stats.inserted} | incomplete={stats.incomplete}"
        f" | non_signal={stats.non_signal}"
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
    client = tg.build_client(settings, catch_up=(args.command == "listen"))
    try:
        await client.connect()
    except Exception as exc:  # noqa: BLE001 - report connection failure cleanly
        print(f"Telegram connection error: {tg.describe_error(exc)}")
        return 2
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
            sources: tuple[str | int, ...] = tuple(args.source) if args.source else settings.probe_sources
            if not sources:
                print("No allowed sources defined (TELEGRAM_PROBE_SOURCES or --source).")
                return 4
            results = await tg.probe_sources(client, sources, settings)
            for result in results:
                print(format_probe_result(result))
            return 0 if all(r.accessible for r in results) else 1

        if args.command == "collect-history":
            return await _run_collect_history(args, settings, client)

        if args.command == "archive-history":
            return await _run_archive_history(args, settings, client)

        if args.command == "listen":
            return await _run_listen(args, settings, client)

        return 1
    finally:
        await client.disconnect()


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
    try:
        return asyncio.run(_run(args, settings))
    except KeyboardInterrupt:
        print("Cancelled.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
