"""Offline tests for the Telegram collector primitives (no network, no real data)."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from telethon import errors

from src.collectors import telegram as tg
from src.config import Settings

BASE_ENV = {"TELEGRAM_API_ID": "123456", "TELEGRAM_API_HASH": "test-hash-value"}
SECRET_BODY = "متن محرمانه پیام که نباید جایی گزارش شود"


def make_settings(**overrides) -> Settings:
    settings = Settings.from_env(environ=dict(BASE_ENV))
    return replace(settings, **overrides) if overrides else settings


class FakeClient:
    """Minimal Telethon-like client. Only read methods exist on purpose."""

    def __init__(self, *, entity=None, entity_error=None, total=3305,
                 newest=None, oldest=None, scan_count=None,
                 connected=True, authorized=True, me=None):
        self._entity = entity if entity is not None else SimpleNamespace(id=1, title="fake")
        self._entity_error = entity_error
        self._total = total
        self._newest = newest
        self._oldest = oldest
        self._scan_count = scan_count
        self._connected = connected
        self._authorized = authorized
        self._me = me

    async def get_entity(self, source):
        if self._entity_error is not None:
            raise self._entity_error
        return self._entity

    async def get_messages(self, entity, limit=0):
        if limit == 0:
            return SimpleNamespace(total=self._total)
        if limit == 1:
            if self._newest is None:
                return []
            return [SimpleNamespace(date=self._newest, text=SECRET_BODY)]
        raise AssertionError("unexpected limit")

    def iter_messages(self, entity, limit=None, reverse=False):
        return self._iter(limit=limit, reverse=reverse)

    async def _iter(self, limit=None, reverse=False):
        if reverse:
            if self._oldest is not None:
                yield SimpleNamespace(date=self._oldest, text=SECRET_BODY)
            return
        total = self._scan_count if self._scan_count is not None else (self._total or 0)
        for i in range(min(total, limit or total)):
            yield SimpleNamespace(date=self._newest, text=SECRET_BODY, seq=i)

    def is_connected(self):
        return self._connected

    async def is_user_authorized(self):
        return self._authorized

    async def get_me(self):
        return self._me


NEWEST = datetime(2026, 12, 19, 17, 0, tzinfo=timezone.utc)
OLDEST = datetime(2024, 12, 5, 9, 32, tzinfo=timezone.utc)


def test_probe_source_success_uses_total():
    client = FakeClient(total=3305, newest=NEWEST, oldest=OLDEST)
    result = asyncio.run(tg.probe_source_history(client, "-1002409572629", make_settings()))
    assert result.accessible is True
    assert result.approx_message_count == 3305
    assert result.count_is_lower_bound is False
    assert result.newest_message_at == NEWEST
    assert result.oldest_message_at == OLDEST
    assert result.error is None
    # message text must never leak into the result
    assert SECRET_BODY not in repr(result)


def test_probe_source_fallback_count_is_lower_bound():
    client = FakeClient(total=0, newest=NEWEST, oldest=OLDEST, scan_count=10)
    settings = make_settings(probe_max_messages=2)
    result = asyncio.run(tg.probe_source_history(client, "somechannel", settings))
    assert result.accessible is True
    assert result.approx_message_count == 2
    assert result.count_is_lower_bound is True


def test_probe_source_empty_channel():
    client = FakeClient(total=0, newest=None, oldest=None, scan_count=0)
    result = asyncio.run(tg.probe_source_history(client, "empty", make_settings()))
    assert result.accessible is True
    assert result.approx_message_count == 0
    assert result.count_is_lower_bound is False
    assert result.newest_message_at is None
    assert result.oldest_message_at is None


def test_probe_source_floodwait_reported_not_retried():
    exc = errors.FloodWaitError(request=None, capture=42)
    client = FakeClient(entity_error=exc)
    result = asyncio.run(tg.probe_source_history(client, "chan", make_settings()))
    assert result.accessible is False
    assert result.error is not None
    assert "FloodWaitError" in result.error
    assert "42" in result.error


def test_probe_source_access_error_reported():
    client = FakeClient(entity_error=errors.UsernameNotOccupiedError(request=None))
    result = asyncio.run(tg.probe_source_history(client, "@nouser", make_settings()))
    assert result.accessible is False
    assert "UsernameNotOccupiedError" in (result.error or "")


def test_probe_sources_delays_between_sources(monkeypatch):
    client = FakeClient(total=1, newest=NEWEST, oldest=OLDEST)
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(tg.asyncio, "sleep", fake_sleep)
    results = asyncio.run(tg.probe_sources(client, ["a", "b", "c"], make_settings(probe_delay_seconds=0.5)))
    assert [r.source for r in results] == ["a", "b", "c"]
    assert sleeps == [0.5, 0.5]


def test_build_client_uses_isolated_session_and_proxy(monkeypatch, tmp_path):
    captured = {}

    class DummyClient:
        def __init__(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs

    monkeypatch.setattr(tg, "TelegramClient", DummyClient)
    session_path = tmp_path / "sessions" / "probe.session"
    settings = make_settings(session_path=session_path)
    tg.build_client(settings)
    args = captured["args"]
    kwargs = captured["kwargs"]
    assert str(session_path) == args[0]
    assert args[1] == settings.api_id
    assert args[2] == settings.api_hash
    assert kwargs["proxy"] == ("socks5", "127.0.0.1", 23334)
    assert kwargs["flood_sleep_threshold"] == settings.flood_sleep_threshold
    assert kwargs["timeout"] == settings.request_timeout
    assert session_path.parent.is_dir()


def test_connection_status_unauthorized_and_authorized():
    client = FakeClient(connected=True, authorized=False)
    status = asyncio.run(tg.connection_status(client))
    assert status["connected"] is True
    assert status["authorized"] is False
    assert status["username"] is None

    me = SimpleNamespace(username="tester", id=777)
    client = FakeClient(connected=True, authorized=True, me=me)
    status = asyncio.run(tg.connection_status(client))
    assert status["authorized"] is True
    assert status["username"] == "tester"
    assert status["user_id"] == 777


def test_cli_format_probe_result_no_content():
    from src.cli import format_probe_result

    ok = tg.ProbeResult(source="chan", accessible=True, approx_message_count=42,
                        newest_message_at=NEWEST, oldest_message_at=OLDEST)
    text = format_probe_result(ok)
    assert "chan" in text and "42" in text and "2026-12-19" in text and "2024-12-05" in text
    assert SECRET_BODY not in text

    bad = tg.ProbeResult(source="chan", accessible=False, error="FloodWaitError: wait 10s required")
    text = format_probe_result(bad)
    assert "Access: no" in text and "FloodWaitError" in text

def test_session_lock_prevents_concurrent_session_open(tmp_path):
    from src.collectors.telegram import SessionLock, SessionLockError

    path = tmp_path / "collector.session"
    first = SessionLock(path)
    second = SessionLock(path)
    first.acquire()
    try:
        with pytest.raises(SessionLockError):
            second.acquire()
    finally:
        first.release()
    second.acquire()
    second.release()


def test_event_channel_id_rejects_private_chats_and_basic_groups():
    assert tg.event_channel_id(SimpleNamespace(chat_id=-1000000000111)) == 111
    assert tg.event_channel_id(SimpleNamespace(chat_id=55555)) is None
    assert tg.event_channel_id(SimpleNamespace(chat_id=-12345)) is None
    assert tg.event_channel_id(SimpleNamespace(chat_id=None)) is None


def test_is_channel_entity_rejects_users_and_chats():
    from telethon.tl.types import Chat, User

    assert tg.is_channel_entity(SimpleNamespace(id=1, username="chan", title="Chan")) is True
    assert tg.is_channel_entity(SimpleNamespace(id=1, first_name="Someone")) is False
    assert tg.is_channel_entity(object.__new__(User)) is False
    assert tg.is_channel_entity(object.__new__(Chat)) is False


def test_message_text_prefers_raw_text_and_preserves_unicode():
    msg = SimpleNamespace(text="formatted", raw_text="متن اصلی raw")
    assert tg.message_text(msg) == "متن اصلی raw"
    assert tg.message_text(SimpleNamespace(text="only formatted", raw_text=None)) == "only formatted"
    assert tg.message_text(SimpleNamespace(text=None, raw_text=None)) is None
