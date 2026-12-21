"""Command line interface for Signal Collector (read-only, never sends messages)."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from datetime import datetime
from typing import Any, Sequence

from src.collectors import telegram as tg
from src.collectors.history import CollectResult, collect_history
from src.config import ConfigError, Settings
from src.database import bootstrap as db_bootstrap
from src.database.postgres import Database


def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return "—"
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
    """Human readable, Persian report of a probe result (no message content)."""
    lines = [f"منبع: {result.source}", f"  دسترسی: {'بله ✅' if result.accessible else 'خیر ⛔'}"]
    if result.accessible:
        count = result.approx_message_count
        if count is None:
            count_txt = "نامشخص"
        elif result.count_is_lower_bound:
            count_txt = f"حداقل {count} (با سقف پیمایش)"
        else:
            count_txt = str(count)
        lines.append(f"  تعداد تقریبی پیام‌ها: {count_txt}")
        lines.append(f"  جدیدترین پیام: {_fmt_dt(result.newest_message_at)}")
        lines.append(f"  قدیمی‌ترین پیام: {_fmt_dt(result.oldest_message_at)}")
    if result.error:
        lines.append(f"  خطا: {result.error}")
    return "\n".join(lines)


def format_collect_result(result: CollectResult) -> str:
    """Persian summary of one collect-history run (no message content)."""
    lines = [
        f"منبع: {result.source} | کانال: {result.title or '—'} (id: {result.channel_id or '—'})",
        f"  وضعیت: {'موفق ✅' if result.status == 'ok' else 'خطا ⛔'} | دریافت: {result.fetched}"
        f" | ذخیره جدید: {result.inserted} | تکراری/ردشده: {result.skipped_existing}",
        f"  بازه پیام‌های ذخیره‌شده: {result.oldest_stored_id or '—'}..{result.newest_stored_id or '—'}"
        f" | ادامه از: {result.resumed_from_id or '—'} | مجموع در دیتابیس: {result.total_in_db}",
        f"  مدت دریافت: {result.duration_s}s",
    ]
    if result.error:
        lines.append(f"  خطا: {result.error}")
    return "\n".join(lines)


def format_db_totals(totals: dict[str, Any]) -> str:
    lines = [
        f"دیتابیس: {totals['sources']} منبع | {totals['messages']} پیام | "
        f"{totals['sync_states']} ردیف sync_state | حجم کل: {_fmt_bytes(totals['db_size_bytes'])}"
    ]
    table_sizes = totals.get("table_sizes_bytes") or {}
    if table_sizes:
        parts = ", ".join(f"{name}: {_fmt_bytes(size)}" for name, size in sorted(table_sizes.items()))
        lines.append(f"  حجم جداول: {parts}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="signal-collector",
        description="Signal Collector — Telegram MTProto collector (read-only)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="احراز هویت محلی و ساخت سشن مستقل پروژه")
    sub.add_parser("check", help="بررسی اتصال MTProto و وضعیت سشن")
    probe = sub.add_parser("probe-history", help="بررسی دسترسی به تاریخچه منابع مجاز")
    probe.add_argument("--source", action="append", default=None,
                       help="منبع (یوزرنیم یا شناسه عددی)؛ قابل تکرار. پیش‌فرض: TELEGRAM_PROBE_SOURCES")
    init = sub.add_parser(
        "db-init",
        help="ساخت نقش و دیتابیس اختصاصی پروژه در PostgreSQL (رمز superuser محلی و بدون نمایش خوانده می‌شود)",
    )
    init.add_argument("--host", default="127.0.0.1")
    init.add_argument("--port", type=int, default=5432)
    init.add_argument("--admin-user", default="postgres")
    sub.add_parser("db-stats", help="نمایش آمار و حجم دیتابیس")
    collect = sub.add_parser("collect-history", help="دریافت و ذخیره تاریخچه پیام‌ها در PostgreSQL")
    collect.add_argument("--source", action="append", default=None,
                         help="منبع (یوزرنیم یا شناسه عددی)؛ قابل تکرار. پیش‌فرض: TELEGRAM_PROBE_SOURCES")
    collect.add_argument("--limit", type=int, default=None,
                         help="حداکثر تعداد پیام برای هر منبع در این اجرا (پیش‌فرض: COLLECT_HISTORY_LIMIT=1000)")
    return parser


async def _run_collect_history(args: argparse.Namespace, settings: Settings, client: Any) -> int:
    sources: tuple[str | int, ...] = tuple(args.source) if args.source else settings.probe_sources
    if not sources:
        print("هیچ منبع مجازی تعریف نشده است (TELEGRAM_PROBE_SOURCES یا --source).")
        return 4
    limit = args.limit if args.limit is not None else settings.collect_history_limit
    if limit <= 0:
        print("--limit باید بزرگ‌تر از صفر باشد.")
        return 2
    try:
        dsn = settings.require_database_url()
    except ConfigError as exc:
        print(f"خطای تنظیمات: {exc}")
        return 2
    db = Database(dsn)
    try:
        db.connect()
        db.ensure_schema()
    except Exception as exc:  # noqa: BLE001 - report DB connection errors cleanly
        print(f"خطای اتصال به PostgreSQL: {tg.describe_error(exc)}")
        return 2
    results: list[CollectResult] = []
    try:
        for idx, source in enumerate(sources):
            result = await collect_history(client, db, source, limit=limit, settings=settings)
            results.append(result)
            print(format_collect_result(result), flush=True)
            if idx < len(sources) - 1 and settings.probe_delay_seconds > 0:
                await asyncio.sleep(settings.probe_delay_seconds)
        try:
            print(format_db_totals(db.totals()))
        except Exception as exc:  # noqa: BLE001 - stats are best effort
            print(f"  (آمار دیتابیس در دسترس نبود: {tg.describe_error(exc)})")
    finally:
        db.close()
    return 0 if all(r.status == "ok" for r in results) else 1


def _run_db_init(args: argparse.Namespace) -> int:
    print("ساخت نقش و دیتابیس اختصاصی Signal Collector (رمز superuser محلی، بدون نمایش خوانده می‌شود)")
    admin_user = input(f"نام کاربر superuser [پیش‌فرض: {args.admin_user}]: ").strip() or args.admin_user
    try:
        admin_password = getpass.getpass(f"رمز کاربر {admin_user}: ")
    except (EOFError, KeyboardInterrupt):
        print("لغو شد.")
        return 130
    if not admin_password:
        print("رمزی وارد نشد؛ لغو شد.")
        return 2
    try:
        result = db_bootstrap.init_project_database(
            host=args.host, port=args.port, admin_user=admin_user, admin_password=admin_password
        )
    except Exception as exc:  # noqa: BLE001 - clean failure message
        print(f"خطا در آماده‌سازی دیتابیس: {tg.describe_error(exc)}")
        return 2
    print(f"  نقش «{result.role_name}»: {'ایجاد شد ✅' if result.role_created else 'از قبل وجود داشت؛ رمز آن چرخش شد ✅'}")
    print(f"  دیتابیس «{result.database_name}» روی {result.host}:{result.port}: "
          f"{'ایجاد شد ✅' if result.database_created else 'از قبل وجود داشت ✅'}")
    print("  جداول sources / messages / sync_state: آماده ✅")
    print("  DATABASE_URL در .env پروژه ذخیره شد (مقدار نمایش داده نمی‌شود) ✅")
    return 0


def _run_db_stats(settings: Settings) -> int:
    try:
        dsn = settings.require_database_url()
    except ConfigError as exc:
        print(f"خطای تنظیمات: {exc}")
        return 2
    db = Database(dsn)
    try:
        db.connect()
        totals = db.totals()
        print(format_db_totals(totals))
        for src in db.list_sources():
            stats = db.message_stats(src["channel_id"])
            name = f"@{src['username']}" if src["username"] else str(src["channel_id"])
            print(f"  {name} (id {src['channel_id']}): {stats['count']} پیام"
                  f" | پیام‌ها: {stats['min_message_id']}..{stats['max_message_id']}"
                  f" | بازه: {_fmt_dt(stats['min_published_at'])} → {_fmt_dt(stats['max_published_at'])}")
    except Exception as exc:  # noqa: BLE001
        print(f"خطای اتصال به PostgreSQL: {tg.describe_error(exc)}")
        return 2
    finally:
        db.close()
    return 0


async def _run(args: argparse.Namespace, settings: Settings) -> int:
    client = tg.build_client(settings)
    try:
        await client.connect()
    except Exception as exc:  # noqa: BLE001 - report connection failure cleanly
        print(f"خطا در اتصال به تلگرام: {tg.describe_error(exc)}")
        return 2
    try:
        status = await tg.connection_status(client)
        if args.command == "login":
            me = await tg.interactive_login(client, settings.phone)
            print("احراز هویت موفق ✅")
            if me is not None:
                print(f"  اکانت: {getattr(me, 'username', None) or getattr(me, 'first_name', '')}"
                      f" (id: {getattr(me, 'id', '—')})")
            print(f"  سشن: {settings.session_path.name}")
            return 0

        if not status["authorized"]:
            print("اتصال برقرار شد، اما سشن هنوز احراز هویت نشده است.")
            print("ابتدا این فرمان را اجرا کن:  python -m src.cli login")
            return 3

        if args.command == "check":
            print("اتصال MTProto: برقرار ✅")
            print("سشن: احراز هویت‌شده ✅")
            print(f"  اکانت: {status['username'] or '—'} (id: {status['user_id'] or '—'})")
            return 0

        if args.command == "probe-history":
            sources: tuple[str | int, ...] = tuple(args.source) if args.source else settings.probe_sources
            if not sources:
                print("هیچ منبع مجازی تعریف نشده است (TELEGRAM_PROBE_SOURCES یا --source).")
                return 4
            results = await tg.probe_sources(client, sources, settings)
            for result in results:
                print(format_probe_result(result))
            return 0 if all(r.accessible for r in results) else 1

        if args.command == "collect-history":
            return await _run_collect_history(args, settings, client)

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
        print(f"خطای تنظیمات: {exc}")
        return 2
    if args.command == "db-stats":
        return _run_db_stats(settings)
    try:
        return asyncio.run(_run(args, settings))
    except KeyboardInterrupt:
        print("لغو شد.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
