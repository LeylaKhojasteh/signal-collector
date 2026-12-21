"""Tests for database bootstrap helpers, schema statements and database settings."""
from pathlib import Path

import pytest

from src.config import ConfigError, Settings
from src.database.bootstrap import build_dsn, set_env_value
from src.database.postgres import SCHEMA_STATEMENTS

BASE_ENV = {"TELEGRAM_API_ID": "123456", "TELEGRAM_API_HASH": "test-hash-value"}


def test_build_dsn_quotes_credentials():
    dsn = build_dsn("signal_collector", "p@ss word/1", "127.0.0.1", 5432, "signal_collector")
    assert dsn == "postgresql://signal_collector:p%40ss%20word%2F1@127.0.0.1:5432/signal_collector"


def test_set_env_value_replaces_and_appends(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_API_ID=1\nDATABASE_URL=postgresql://old\nOTHER=keep\n", encoding="utf-8")
    set_env_value(env, "DATABASE_URL", "postgresql://new")
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines == ["TELEGRAM_API_ID=1", "DATABASE_URL=postgresql://new", "OTHER=keep"]
    set_env_value(env, "COLLECT_BATCH_SIZE", "50")
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines[-1] == "COLLECT_BATCH_SIZE=50"
    assert "OTHER=keep" in lines


def test_schema_has_three_tables_and_unique_constraint():
    schema = "\n".join(SCHEMA_STATEMENTS)
    for table in ("sources", "messages", "sync_state", "message_versions", "live_state"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in schema
    for column in ("channel_id", "message_id", "text", "published_at", "received_at",
                   "edited_at", "deleted_at", "version", "reason"):
        assert column in schema
    assert "UNIQUE (channel_id, message_id)" in schema
    assert "UNIQUE (channel_id, message_id, version)" in schema
    assert "ALTER TABLE messages ADD COLUMN IF NOT EXISTS deleted_at" in schema


def test_database_and_collect_settings():
    env = dict(BASE_ENV, DATABASE_URL="postgresql://u:secret-pw@127.0.0.1:5432/db",
               COLLECT_HISTORY_LIMIT="250", COLLECT_BATCH_SIZE="40")
    settings = Settings.from_env(environ=env)
    assert settings.database_url.startswith("postgresql://u:")
    assert settings.collect_history_limit == 250
    assert settings.collect_batch_size == 40
    assert "secret-pw" not in repr(settings)
    assert settings.require_database_url() == env["DATABASE_URL"]


def test_require_database_url_raises_when_missing():
    settings = Settings.from_env(environ=dict(BASE_ENV))
    with pytest.raises(ConfigError):
        settings.require_database_url()
