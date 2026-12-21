"""Offline tests for the live collector (fake DB + fake Telethon-like client/events)."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from telethon import errors

from src.collectors import live
from src.collectors.live import (
    LiveCollector, LiveStats, catch_up_source, check_membership, event_channel_id,
    process_deleted_messages, process_edited_message, process_new_message,
    run_live_listen,
)
from src.config import ConfigError, Settings
from src.database.postgres import LiveState

BASE_ENV = {"TELEGRAM_API_ID": "123456", "TELEGRAM_API_HASH": "test-hash-value"}
NOW = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)
UNICODE_TEXT = "سیگنال خرید ✅ LONG BTC Entry 50000 TP1 51000 SL 49000"


def make_settings(**overrides) -> Settings:
    settings = Settings.from_env(environ=dict(BASE_ENV))
    return replace(settings, **overrides) if overrides else settings


def make_msg(mid: int, text: str = "", date=None, edit_date=None):
    return SimpleNamespace(id=mid, text=text, date=date or (NOW - timedelta(seconds=1)),
                           edit_date=edit_date)


class FakeLiveDB:
    def __init__(self):
        self.messages = {}   # (cid, mid) -> dict
        self.versions = {}   # (cid, mid) -> list[dict]
        self.live_state = {}  # cid -> dict
        self.commits = 0
        self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def insert_message(self, row):
        key = (row.channel_id, row.message_id)
        if key in self.messages:
            return False
        self.messages[key] = dict(text=row.text, published_at=row.published_at,
                                  received_at=row.received_at, edited_at=row.edited_at,
                                  deleted_at=None)
        return True

    def get_message(self, channel_id, message_id):
        return self.messages.get((channel_id, message_id))

    def update_message_content(self, channel_id, message_id, *, text, edited_at):
        row = self.messages.get((channel_id, message_id))
        if row is None:
            return 0
        row["text"] = text
        if edited_at is not None:
            row["edited_at"] = edited_at
        return 1

    def add_message_version(self, channel_id, message_id, *, text, published_at, edited_at,
                            reason, recorded_at=None):
        hist = self.versions.setdefault((channel_id, message_id), [])
        version = (hist[-1]["version"] + 1) if hist else 1
        hist.append(dict(version=version, text=text, published_at=published_at,
                         edited_at=edited_at, reason=reason, recorded_at=recorded_at))
        return version

    def prune_message_versions(self, channel_id, message_id, *, keep_from_version):
        hist = self.versions.get((channel_id, message_id), [])
        kept = [v for v in hist if v["version"] >= keep_from_version]
        removed = len(hist) - len(kept)
        self.versions[(channel_id, message_id)] = kept
        return removed

    def mark_messages_deleted(self, channel_id, message_ids, *, deleted_at=None):
        n = 0
        for mid in message_ids:
            row = self.messages.get((channel_id, int(mid)))
            if row is not None and row["deleted_at"] is None:
                row["deleted_at"] = deleted_at or NOW
                n += 1
        return n

    def get_live_state(self, channel_id):
        st = self.live_state.get(channel_id)
        if st is None:
            return None
        return LiveState(channel_id=channel_id, **st)

    def upsert_live_state(self, channel_id, *, last_message_id, last_event_at, caught_up_at,
                          events_total, status, last_error=None):
        self.live_state[channel_id] = dict(last_message_id=last_message_id, last_event_at=last_event_at,
                                           caught_up_at=caught_up_at, events_total=events_total,
                                           status=status, last_error=last_error, updated_at=NOW)

    def message_stats(self, channel_id):
        rows = [v for (cid, _mid), v in self.messages.items() if cid == channel_id]
        ids = [mid for (cid, mid) in self.messages if cid == channel_id]
        return {"count": len(rows), "min_message_id": min(ids) if ids else None,
                "max_message_id": max(ids) if ids else None,
                "min_published_at": None, "max_published_at": None}

    def ensure_schema(self):
        pass


def test_process_new_message_stores_unicode_and_detects_duplicates():
    db = FakeLiveDB()
    stats = LiveStats(started_at=NOW)
    msg = make_msg(100, UNICODE_TEXT, date=NOW - timedelta(seconds=1.5))
    assert process_new_message(db, 111, msg, settings=make_settings(), stats=stats, now=NOW) is True
    row = db.messages[(111, 100)]
    assert row["text"] == UNICODE_TEXT  # original Unicode kept
    assert db.versions[(111, 100)][0]["version"] == 1
    assert db.versions[(111, 100)][0]["reason"] == "new"
    assert db.live_state[111]["last_message_id"] == 100
    assert db.live_state[111]["events_total"] == 1
    assert stats.new_messages == 1
    assert 1.4 <= stats.latencies[0] <= 1.6

    assert process_new_message(db, 111, msg, settings=make_settings(), stats=stats, now=NOW) is False
    assert stats.duplicates_skipped == 1 and stats.new_messages == 1
    assert len(db.versions[(111, 100)]) == 1
    assert db.live_state[111]["events_total"] == 1


def test_edit_updates_row_and_prunes_previous_version_by_default():
    db = FakeLiveDB()
    settings = make_settings()
    process_new_message(db, 111, make_msg(5, "old text"), settings=settings, now=NOW)
    edited = make_msg(5, "new text", edit_date=NOW)
    version = process_edited_message(db, 111, edited, settings=settings, stats=None, now=NOW)
    assert version == 2
    row = db.messages[(111, 5)]
    assert row["text"] == "new text" and row["edited_at"] == NOW and row["received_at"] is not None
    hist = db.versions[(111, 5)]
    assert [v["version"] for v in hist] == [2]  # previous version not retained without authorization
    assert hist[0]["reason"] == "edit"
    assert db.live_state[111]["events_total"] == 2


def test_edit_keeps_previous_versions_when_authorized():
    db = FakeLiveDB()
    settings = make_settings(live_keep_previous_versions=True)
    process_new_message(db, 111, make_msg(5, "old"), settings=settings, now=NOW)
    process_edited_message(db, 111, make_msg(5, "new", edit_date=NOW), settings=settings, now=NOW)
    hist = db.versions[(111, 5)]
    assert [v["version"] for v in hist] == [1, 2]
    assert [v["text"] for v in hist] == ["old", "new"]


def test_edit_of_unknown_message_creates_row_and_version():
    db = FakeLiveDB()
    settings = make_settings()
    version = process_edited_message(db, 111, make_msg(9, "edited unseen", edit_date=NOW),
                                     settings=settings, now=NOW)
    assert version == 1
    assert db.messages[(111, 9)]["text"] == "edited unseen"
    assert db.versions[(111, 9)][0]["reason"] == "edit"


def test_deleted_messages_are_marked_and_scoped_to_channel():
    db = FakeLiveDB()
    for cid, mid in ((111, 1), (111, 2), (222, 1)):
        process_new_message(db, cid, make_msg(mid, "x"), settings=make_settings(), now=NOW)
    stats = LiveStats(started_at=NOW)
    marked = process_deleted_messages(db, 111, [1, 2, 999], stats=stats, now=NOW)
    assert marked == 2
    assert db.messages[(111, 1)]["deleted_at"] == NOW
    assert db.messages[(111, 2)]["deleted_at"] == NOW
    assert db.messages[(222, 1)]["deleted_at"] is None  # other channel untouched
    assert stats.deleted_events == 1 and stats.deleted_messages_marked == 2
    assert db.live_state[222]["events_total"] == 1  # unchanged for other channel


class FakeCatchUpClient:
    def __init__(self, messages_by_call):
        self.messages_by_call = list(messages_by_call)
        self.calls = []

    def iter_messages(self, entity, min_id=None, reverse=False, limit=None):
        return self._iter(entity, min_id, reverse, limit)

    async def _iter(self, entity, min_id, reverse, limit):
        self.calls.append({"entity_id": entity.id, "min_id": min_id, "reverse": reverse, "limit": limit})
        batch = self.messages_by_call.pop(0) if self.messages_by_call else []
        for m in batch:
            yield m


def test_catch_up_resumes_from_baseline_and_skips_duplicates():
    db = FakeLiveDB()
    process_new_message(db, 111, make_msg(10, "existing"), settings=make_settings(), now=NOW)
    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    client = FakeCatchUpClient([[make_msg(12, "a"), make_msg(11, "b"), make_msg(10, "dup")], []])
    settings = make_settings(live_catch_up_limit=50)
    stats = LiveStats(started_at=NOW)
    recovered = asyncio.run(catch_up_source(client, db, entity, settings=settings, stats=stats))
    assert recovered == 2
    assert client.calls[0] == {"entity_id": 111, "min_id": 10, "reverse": True, "limit": 50}
    assert db.messages[(111, 12)]["text"] == "a"
    assert db.versions[(111, 12)][0]["reason"] == "catch_up"
    assert db.live_state[111]["last_message_id"] == 12
    assert db.live_state[111]["caught_up_at"] is not None
    assert db.live_state[111]["events_total"] == 3  # 1 new + 2 catch-up events

    recovered2 = asyncio.run(catch_up_source(client, db, entity, settings=settings, stats=stats))
    assert recovered2 == 0
    assert client.calls[1]["min_id"] == 12


def test_catch_up_without_baseline_fetches_latest_bounded():
    db = FakeLiveDB()
    entity = SimpleNamespace(id=333, username=None, title="NoHistory")
    client = FakeCatchUpClient([[make_msg(3, "a"), make_msg(2, "b"), make_msg(1, "c")]])
    recovered = asyncio.run(catch_up_source(client, db, entity, settings=make_settings(), stats=None))
    assert recovered == 3
    assert client.calls[0]["min_id"] is None and client.calls[0]["reverse"] is False
    assert client.calls[0]["limit"] == 200


def _event(chat_id, *, message=None, deleted_ids=None):
    return SimpleNamespace(chat_id=chat_id, message=message, deleted_ids=deleted_ids)


def test_event_handlers_only_process_allowed_channels():
    db = FakeLiveDB()
    printed = []
    entity = SimpleNamespace(id=111, username="allowed", title="Allowed")
    collector = LiveCollector(None, db, make_settings(), {111: entity}, {111: "@allowed"}, print_fn=printed.append)
    assert event_channel_id(_event(-1000000000111)) == 111
    assert event_channel_id(SimpleNamespace(chat_id=None)) is None

    # allowed channel new message
    asyncio.run(collector.on_new_message(_event(-1000000000111, message=make_msg(7, UNICODE_TEXT))))
    assert (111, 7) in db.messages and collector.stats.new_messages == 1
    assert collector.stats.ignored_events == 0
    assert any("[event] NEW @allowed msg=7" in line for line in printed)

    # private chat / other channel -> ignored, nothing stored
    asyncio.run(collector.on_new_message(_event(-1000000000999, message=make_msg(1, "secret"))))
    asyncio.run(collector.on_new_message(_event(55555, message=make_msg(2, "private"))))
    assert (999, 1) not in db.messages and (55555, 2) not in db.messages
    assert collector.stats.ignored_events == 2

    # allowed edit + delete
    asyncio.run(collector.on_message_edited(_event(-1000000000111, message=make_msg(7, "edited text", edit_date=NOW))))
    assert db.messages[(111, 7)]["text"] == "edited text"
    assert collector.stats.edited_messages == 1
    asyncio.run(collector.on_message_deleted(_event(-1000000000111, deleted_ids=[7])))
    assert db.messages[(111, 7)]["deleted_at"] is not None
    assert collector.stats.deleted_events == 1

    # delete event for other channel ignored
    asyncio.run(collector.on_message_deleted(_event(-1000000000999, deleted_ids=[7])))
    assert collector.stats.ignored_events == 3

    # message content never appears in printed lines
    joined = "\n".join(printed)
    assert UNICODE_TEXT not in joined and "edited text" not in joined and "secret" not in joined


class FakeRunClient:
    """Fake Telethon client for the listen loop: supports disconnect/reconnect + call."""

    def __init__(self, catch_up_batches):
        self.connected = True
        self.connect_calls = 0
        self.handlers = []
        self.catch_up_batches = list(catch_up_batches)
        self.iter_calls = []

    def is_connected(self):
        return self.connected

    async def connect(self):
        self.connect_calls += 1
        self.connected = True

    def add_event_handler(self, callback, event_builder):
        self.handlers.append((callback, event_builder))

    async def __call__(self, request):
        raise errors.UserNotParticipantError(request=None)

    def iter_messages(self, entity, min_id=None, reverse=False, limit=None):
        return self._iter(entity, min_id)

    async def _iter(self, entity, min_id):
        self.iter_calls.append(min_id)
        batch = self.catch_up_batches.pop(0) if self.catch_up_batches else []
        for m in batch:
            yield m


def test_run_loop_detects_disconnect_reconnects_and_recovers():
    db = FakeLiveDB()
    process_new_message(db, 111, make_msg(40, "before"), settings=make_settings(), now=NOW)
    entity = SimpleNamespace(id=111, username="allowed", title="Allowed")
    client = FakeRunClient([[make_msg(50, "missed while offline")], []])
    printed = []
    settings = make_settings(live_catch_up_interval=0.0)  # disable periodic catch-up for the test
    collector = LiveCollector(client, db, settings, {111: entity}, {111: "@allowed"}, print_fn=printed.append)

    async def scenario():
        async def dropper():
            await asyncio.sleep(0.15)
            client.connected = False
        asyncio.create_task(dropper())
        return await collector.run(duration=1.3)

    stats = asyncio.run(scenario())
    assert client.handlers and len(client.handlers) == 3
    assert stats.membership == {"@allowed": "not-member"}
    assert stats.disconnected_events == 1
    assert stats.reconnects == 1 and client.connect_calls == 1
    assert stats.catch_up_runs == 2  # initial + after reconnect
    assert stats.catch_up_recovered == 1
    assert db.messages[(111, 50)]["text"] == "missed while offline"
    assert db.live_state[111]["last_message_id"] == 50
    assert any("[live] reconnected" in line for line in printed)


class FakeMemberClient(FakeRunClient):
    async def __call__(self, request):
        return True  # pretend member


def test_membership_check_states():
    entity = SimpleNamespace(id=111)
    assert asyncio.run(check_membership(FakeMemberClient([]), entity)) is True
    assert asyncio.run(check_membership(FakeRunClient([]), entity)) is False

    class Weird(FakeRunClient):
        async def __call__(self, request):
            raise RuntimeError("boom")

    assert asyncio.run(check_membership(Weird([]), entity)) is None


def test_run_live_listen_resolves_sources_and_reports_resolution_errors():
    db = FakeLiveDB()
    printed = []

    class ResolveClient(FakeRunClient):
        async def get_entity(self, source):
            if str(source).startswith("@bad"):
                raise errors.UsernameNotOccupiedError(request=None)
            return SimpleNamespace(id=777, username="ok", title="Ok")

    stats = asyncio.run(run_live_listen(
        ResolveClient([[]]), db, ["@ok", "@bad"], settings=make_settings(live_catch_up_interval=0.0),
        duration=0.05, print_fn=printed.append,
    ))
    assert any("resolve @bad" in e for e in stats.errors)
    assert stats.membership == {"@ok": "not-member"}


def test_live_settings_parsing_and_bool_validation():
    env = dict(BASE_ENV, LIVE_LISTEN_SECONDS="90", LIVE_CATCH_UP_LIMIT="40",
               LIVE_CATCH_UP_INTERVAL="5.5", LIVE_KEEP_PREVIOUS_VERSIONS="yes")
    settings = Settings.from_env(environ=env)
    assert settings.live_listen_seconds == 90
    assert settings.live_catch_up_limit == 40
    assert settings.live_catch_up_interval == 5.5
    assert settings.live_keep_previous_versions is True
    assert Settings.from_env(environ=dict(BASE_ENV)).live_keep_previous_versions is False
    try:
        Settings.from_env(environ=dict(BASE_ENV, LIVE_KEEP_PREVIOUS_VERSIONS="maybe"))
        raised = False
    except ConfigError:
        raised = True
    assert raised
