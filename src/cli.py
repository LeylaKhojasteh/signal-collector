"""Command line interface for Signal Collector (read-only, never sends messages)."""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from typing import Sequence

from src.collectors import telegram as tg
from src.config import ConfigError, Settings


def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is not None:
        return value.strftime("%Y-%m-%d %H:%M UTC")
    return value.strftime("%Y-%m-%d %H:%M")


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
    return parser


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

        return 1
    finally:
        await client.disconnect()


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"خطای تنظیمات: {exc}")
        return 2
    try:
        return asyncio.run(_run(args, settings))
    except KeyboardInterrupt:
        print("لغو شد.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
