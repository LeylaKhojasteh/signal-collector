"""Configuration loading for Signal Collector.

All secrets (API id/hash, phone) come from the local, git-ignored ``.env`` file.
``Settings`` never exposes those values in its ``repr``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"
DEFAULT_PROXY = "socks5://127.0.0.1:23334"
DEFAULT_SESSION_PATH = "sessions/signal_collector.session"
DEFAULT_CRYPTO_BENCHMARK_EXCHANGE = "BINANCE"


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


def parse_proxy(raw: str) -> tuple[str, str, int]:
    """Parse ``socks5://host:port`` into Telethon's proxy tuple."""
    parsed = urlparse(raw.strip())
    if parsed.scheme not in ("socks5", "socks5h"):
        raise ConfigError("TELEGRAM_PROXY must use the socks5:// scheme (e.g. socks5://127.0.0.1:23334)")
    if not parsed.hostname or not parsed.port:
        raise ConfigError("TELEGRAM_PROXY must include host and port")
    return ("socks5", parsed.hostname, int(parsed.port))


def parse_sources(raw: str) -> tuple[str | int, ...]:
    """Parse a comma separated list of channel usernames/ids into peers."""
    out: list[str | int] = []
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            out.append(int(item))
        except ValueError:
            out.append(item.lstrip("@"))
    return tuple(out)


def _env_int(environ: Mapping[str, str], name: str, default: int) -> int:
    raw = (environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc


def _env_float(environ: Mapping[str, str], name: str, default: float) -> float:
    raw = (environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc


@dataclass(frozen=True)
class Settings:
    api_id: int = field(repr=False)
    api_hash: str = field(repr=False)
    phone: str = field(default="", repr=False)
    session_path: Path = PROJECT_ROOT / DEFAULT_SESSION_PATH
    proxy: tuple[str, str, int] = ("socks5", "127.0.0.1", 23334)
    probe_max_messages: int = 5000
    probe_delay_seconds: float = 0.3
    flood_sleep_threshold: int = 30
    request_timeout: int = 15
    database_url: str = field(default="", repr=False)
    collect_history_limit: int = 1000
    collect_batch_size: int = 100
    live_listen_seconds: int = 60
    live_catch_up_limit: int = 200
    live_catch_up_interval: float = 0.0
    live_catch_up_wait_seconds: float = 15.0
    crypto_benchmark_exchange: str = DEFAULT_CRYPTO_BENCHMARK_EXCHANGE

    def benchmark_exchange_for(self, asset_class: str | None) -> str | None:
        """Benchmark venue for future crypto backtesting; None for other assets."""
        if (asset_class or "").strip().upper() != "CRYPTO":
            return None
        return self.crypto_benchmark_exchange

    def require_database_url(self) -> str:
        if not self.database_url:
            raise ConfigError(
                "DATABASE_URL is not set in .env; run `python -m src.cli db-init` first"
            )
        return self.database_url

    @classmethod
    def from_env(
        cls,
        env_file: Path | str | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> "Settings":
        if environ is None:
            load_dotenv(env_file or DEFAULT_ENV_FILE, override=False)
            environ = os.environ

        raw_id = (environ.get("TELEGRAM_API_ID") or "").strip()
        raw_hash = (environ.get("TELEGRAM_API_HASH") or "").strip()
        if not raw_id or not raw_hash:
            raise ConfigError("TELEGRAM_API_ID and TELEGRAM_API_HASH must be set in .env")
        try:
            api_id = int(raw_id)
        except ValueError as exc:
            raise ConfigError("TELEGRAM_API_ID must be an integer") from exc

        session_raw = (environ.get("TELEGRAM_SESSION_PATH") or DEFAULT_SESSION_PATH).strip()
        session_path = Path(session_raw)
        if not session_path.is_absolute():
            session_path = PROJECT_ROOT / session_path

        proxy = parse_proxy(environ.get("TELEGRAM_PROXY") or DEFAULT_PROXY)

        return cls(
            api_id=api_id,
            api_hash=raw_hash,
            phone=(environ.get("TELEGRAM_PHONE") or "").strip(),
            session_path=session_path,
            proxy=proxy,
            probe_max_messages=_env_int(environ, "TELEGRAM_PROBE_MAX_MESSAGES", 5000),
            probe_delay_seconds=_env_float(environ, "TELEGRAM_PROBE_DELAY", 0.3),
            flood_sleep_threshold=_env_int(environ, "TELEGRAM_FLOOD_SLEEP_THRESHOLD", 30),
            request_timeout=_env_int(environ, "TELEGRAM_TIMEOUT", 15),
            database_url=(environ.get("DATABASE_URL") or "").strip(),
            collect_history_limit=_env_int(environ, "COLLECT_HISTORY_LIMIT", 1000),
            collect_batch_size=_env_int(environ, "COLLECT_BATCH_SIZE", 100),
            live_listen_seconds=_env_int(environ, "LIVE_LISTEN_SECONDS", 60),
            live_catch_up_limit=_env_int(environ, "LIVE_CATCH_UP_LIMIT", 200),
            live_catch_up_interval=_env_float(environ, "LIVE_CATCH_UP_INTERVAL", 0.0),
            live_catch_up_wait_seconds=_env_float(
                environ, "LIVE_CATCH_UP_WAIT_SECONDS", 15.0
            ),
            crypto_benchmark_exchange=(
                (environ.get("CRYPTO_BENCHMARK_EXCHANGE") or "").strip()
                or DEFAULT_CRYPTO_BENCHMARK_EXCHANGE
            ).upper(),
        )
