"""Tests for configuration loading (no real secrets involved)."""
from pathlib import Path

import pytest

from src.config import ConfigError, PROJECT_ROOT, Settings, parse_proxy, parse_sources

BASE_ENV = {
    "TELEGRAM_API_ID": "123456",
    "TELEGRAM_API_HASH": "test-hash-value",
}


def test_defaults_and_types():
    settings = Settings.from_env(environ=dict(BASE_ENV))
    assert settings.api_id == 123456
    assert settings.proxy == ("socks5", "127.0.0.1", 23334)
    assert settings.session_path == PROJECT_ROOT / "sessions" / "signal_collector.session"
    assert settings.probe_max_messages == 5000
    assert settings.probe_delay_seconds == 0.3
    assert settings.flood_sleep_threshold == 30
    assert settings.request_timeout == 15


def test_parse_proxy_and_sources():
    env = dict(BASE_ENV)
    env.update({
        "TELEGRAM_PROXY": "socks5://127.0.0.1:12345",
        "TELEGRAM_PROBE_MAX_MESSAGES": "250",
        "TELEGRAM_PROBE_DELAY": "1.5",
        "TELEGRAM_SESSION_PATH": "var/custom.session",
        "LIVE_CATCH_UP_WAIT_SECONDS": "7.5",
    })
    settings = Settings.from_env(environ=env)
    assert settings.proxy == ("socks5", "127.0.0.1", 12345)
    assert settings.probe_max_messages == 250
    assert settings.live_catch_up_wait_seconds == 7.5
    assert settings.probe_delay_seconds == 1.5
    assert settings.session_path == PROJECT_ROOT / "var" / "custom.session"
    assert settings.session_path.is_absolute()


def test_invalid_proxy_scheme_and_port():
    with pytest.raises(ConfigError):
        parse_proxy("http://127.0.0.1:8080")
    with pytest.raises(ConfigError):
        parse_proxy("socks5://127.0.0.1")


def test_missing_credentials_raises():
    with pytest.raises(ConfigError):
        Settings.from_env(environ={})
    with pytest.raises(ConfigError):
        Settings.from_env(environ={"TELEGRAM_API_ID": "1"})


def test_invalid_numbers_raise():
    env = dict(BASE_ENV, TELEGRAM_API_ID="abc")
    with pytest.raises(ConfigError):
        Settings.from_env(environ=env)
    env = dict(BASE_ENV, TELEGRAM_PROBE_MAX_MESSAGES="ten")
    with pytest.raises(ConfigError):
        Settings.from_env(environ=env)


def test_secrets_hidden_in_repr():
    settings = Settings.from_env(environ=dict(BASE_ENV, TELEGRAM_PHONE="+980000000000"))
    text = repr(settings)
    assert "test-hash-value" not in text
    assert "123456" not in text
    assert "980000000000" not in text


def test_parse_sources_empty_items():
    assert parse_sources("") == ()
    assert parse_sources(" , @a , ") == ("a",)


def test_crypto_benchmark_exchange_is_configurable_and_crypto_only():
    settings = Settings.from_env(environ=dict(BASE_ENV))
    assert settings.crypto_benchmark_exchange == "BINANCE"
    assert settings.benchmark_exchange_for("CRYPTO") == "BINANCE"
    assert settings.benchmark_exchange_for("FOREX") is None
    assert settings.benchmark_exchange_for("METAL") is None
    assert settings.benchmark_exchange_for("COMMODITY") is None
    assert settings.benchmark_exchange_for(None) is None

    custom = Settings.from_env(environ=dict(BASE_ENV, CRYPTO_BENCHMARK_EXCHANGE="okx"))
    assert custom.crypto_benchmark_exchange == "OKX"
    assert custom.benchmark_exchange_for("CRYPTO") == "OKX"
