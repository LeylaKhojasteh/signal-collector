"""Offline tests for the live collector (fake DB + fake Telethon-like client/events)."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from telethon import errors

from src.collectors.live import (
    ApiRequestCounter, LiveCollector, LiveStats, check_membership, event_channel_id,
    process_deleted_messages, process_edited_message, process_new_message, reconcile_source,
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


def marked(cid: int) -> int:
    return -1000000000000 - cid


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
    assert db.live_state[111]["events_total"] == 1
    # live events must NOT advance the recovery checkpoint
    assert db.live_state[111]["last_message_id"] is None
    assert stats.new_messages == 1
    assert 1.4 <= stats.latencies[0] <= 1.6

    assert process_new_message(db, 111, msg, settings=make_settings(), stats=stats, now=NOW) is False
    assert stats.duplicates_skipped == 1 and stats.new_messages == 1
    assert len(db.versions[(111, 100)]) == 1
    assert db.live_state[111]["events_total"] == 1

    # reconciliation path (advance_checkpoint=True) moves the checkpoint
    assert process_new_message(db, 111, make_msg(101, "reconciled"), settings=make_settings(),
                               stats=None, now=NOW, reason="catch_up", advance_checkpoint=True) is True
    assert db.live_state[111]["last_message_id"] == 101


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
    assert db.live_state[111]["last_message_id"] is None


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


class FakeReconcileClient:
    """iter_messages returns queued batches; records (min_id, reverse, limit) calls."""

    def __init__(self, batches, *, fail_after=None, fail_exc=None):
        self.batches = list(batches)
        self.calls = []
        self.fail_after = fail_after
        self.fail_exc = fail_exc

    def iter_messages(self, entity, min_id=None, reverse=False, limit=None):
        self.calls.append({"entity_id": entity.id, "min_id": min_id, "reverse": reverse, "limit": limit})
        return self._iter()

    async def _iter(self):
        batch = self.batches.pop(0) if self.batches else []
        yielded = 0
        for m in batch:
            if self.fail_after is not None and yielded >= self.fail_after:
                raise self.fail_exc
            yielded += 1
            yield m


def test_reconcile_resumes_from_checkpoint_and_dedupes():
    db = FakeLiveDB()
    process_new_message(db, 111, make_msg(10, "existing"), settings=make_settings(), now=NOW)
    db.live_state[111]["last_message_id"] = 10
    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    client = FakeReconcileClient([[make_msg(11, "a"), make_msg(12, "b"), make_msg(11, "a"), make_msg(10, "existing")], []])
    settings = make_settings(live_catch_up_limit=50)
    stats = LiveStats(started_at=NOW - timedelta(seconds=5))
    counts = asyncio.run(reconcile_source(client, db, entity, settings=settings, stats=stats,
                                          session_window=(NOW - timedelta(seconds=5), NOW)))
    assert counts["new"] == 2 and counts["skipped"] == 2 and counts["last_id"] == 12
    assert client.calls[0] == {"entity_id": 111, "min_id": 10, "reverse": True, "limit": 50}
    assert db.messages[(111, 12)]["text"] == "b"
    assert db.versions[(111, 12)][0]["reason"] == "catch_up"
    assert db.live_state[111]["last_message_id"] == 12
    assert db.live_state[111]["caught_up_at"] is not None
    assert stats.missed_recovered == 2  # both dated NOW-1s, inside the session window

    counts2 = asyncio.run(reconcile_source(client, db, entity, settings=settings, stats=stats))
    assert counts2["new"] == 0 and client.calls[1]["min_id"] == 12
    assert db.live_state[111]["last_message_id"] == 12


def test_reconcile_paginates_until_exhausted():
    db = FakeLiveDB()
    process_new_message(db, 111, make_msg(10, "base"), settings=make_settings(), now=NOW)
    db.live_state[111]["last_message_id"] = 10
    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    client = FakeReconcileClient([[make_msg(11, "a"), make_msg(12, "b")], [make_msg(13, "c")]])
    counts = asyncio.run(reconcile_source(client, db, entity, settings=make_settings(live_catch_up_limit=2)))
    assert counts["new"] == 3 and counts["pages"] == 2 and counts["last_id"] == 13
    assert client.calls[0]["min_id"] == 10 and client.calls[1]["min_id"] == 12
    assert db.live_state[111]["last_message_id"] == 13


def test_reconcile_without_baseline_seeds_newest_and_sets_checkpoint():
    db = FakeLiveDB()
    entity = SimpleNamespace(id=333, username=None, title="NoHistory")
    client = FakeReconcileClient([[make_msg(3, "c"), make_msg(2, "b"), make_msg(1, "a")]])
    counts = asyncio.run(reconcile_source(client, db, entity, settings=make_settings()))
    assert counts["new"] == 3 and counts["last_id"] == 3
    assert client.calls[0]["min_id"] is None and client.calls[0]["reverse"] is False
    assert client.calls[0]["limit"] == 200
    assert db.live_state[333]["last_message_id"] == 3


def test_reconcile_recovers_edits_but_not_deletions():
    db = FakeLiveDB()
    settings = make_settings()
    process_new_message(db, 111, make_msg(7, "old text"), settings=settings, now=NOW)
    process_new_message(db, 111, make_msg(8, "same"), settings=settings, now=NOW)
    process_new_message(db, 111, make_msg(9, "will vanish"), settings=settings, now=NOW)
    db.live_state[111]["last_message_id"] = 7
    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    # server history: msg 7 was edited, 8 unchanged, 9 deleted (absent), 10 new
    client = FakeReconcileClient([[make_msg(7, "new text", edit_date=NOW), make_msg(8, "same"), make_msg(10, "fresh")]])
    counts = asyncio.run(reconcile_source(client, db, entity, settings=settings))
    assert counts["edits"] == 1 and counts["new"] == 1 and counts["skipped"] == 1
    assert db.messages[(111, 7)]["text"] == "new text"
    assert [v["version"] for v in db.versions[(111, 7)]] == [2]  # pruned v1
    assert db.messages[(111, 9)]["deleted_at"] is None  # deletions are not recoverable from history
    assert db.live_state[111]["last_message_id"] == 10


def test_reconcile_interrupted_keeps_last_committed_checkpoint():
    db = FakeLiveDB()
    process_new_message(db, 111, make_msg(20, "base"), settings=make_settings(), now=NOW)
    db.live_state[111]["last_message_id"] = 20
    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    client = FakeReconcileClient([[make_msg(21, "a"), make_msg(22, "b"), make_msg(23, "c")]],
                                 fail_after=2, fail_exc=ConnectionError("connection lost"))
    raised = False
    try:
        asyncio.run(reconcile_source(client, db, entity, settings=make_settings()))
    except ConnectionError:
        raised = True
    assert raised
    assert (111, 21) in db.messages and (111, 22) in db.messages and (111, 23) not in db.messages
    assert db.live_state[111]["last_message_id"] == 22  # only processed ids advance the checkpoint
    assert db.rollbacks >= 1
    # next pass resumes exactly from 22
    client2 = FakeReconcileClient([[make_msg(23, "c")]])
    counts = asyncio.run(reconcile_source(client2, db, entity, settings=make_settings()))
    assert client2.calls[0]["min_id"] == 22 and counts["new"] == 1
    assert db.live_state[111]["last_message_id"] == 23


def _event(chat_id, *, message=None, deleted_ids=None):
    return SimpleNamespace(chat_id=chat_id, message=message, deleted_ids=deleted_ids)


def test_event_handlers_only_process_allowed_channels():
    db = FakeLiveDB()
    printed = []
    entity = SimpleNamespace(id=111, username="allowed", title="Allowed")
    collector = LiveCollector(None, db, make_settings(), {111: entity}, {111: "@allowed"}, print_fn=printed.append)
    assert event_channel_id(_event(marked(111))) == 111
    assert event_channel_id(SimpleNamespace(chat_id=None)) is None

    asyncio.run(collector.on_new_message(_event(marked(111), message=make_msg(7, UNICODE_TEXT))))
    assert (111, 7) in db.messages and collector.stats.new_messages == 1
    assert collector.stats.ignored_events == 0
    assert db.live_state[111]["last_message_id"] is None  # live event never advances checkpoint
    assert any("[event] NEW @allowed msg=7" in line for line in printed)

    # private chat / other channel -> ignored, nothing stored
    asyncio.run(collector.on_new_message(_event(marked(999), message=make_msg(1, "secret"))))
    asyncio.run(collector.on_new_message(_event(55555, message=make_msg(2, "private"))))
    assert (999, 1) not in db.messages and (55555, 2) not in db.messages
    assert collector.stats.ignored_events == 2

    # allowed edit + delete
    asyncio.run(collector.on_message_edited(_event(marked(111), message=make_msg(7, "edited text", edit_date=NOW))))
    assert db.messages[(111, 7)]["text"] == "edited text"
    assert collector.stats.edited_messages == 1
    asyncio.run(collector.on_message_deleted(_event(marked(111), deleted_ids=[7])))
    assert db.messages[(111, 7)]["deleted_at"] is not None
    assert collector.stats.deleted_events == 1

    # delete event for other channel ignored
    asyncio.run(collector.on_message_deleted(_event(marked(999), deleted_ids=[7])))
    assert collector.stats.ignored_events == 3

    joined = "\n".join(printed)
    assert UNICODE_TEXT not in joined and "edited text" not in joined and "secret" not in joined


class FakeRunClient:
    """Fake Telethon client: native auto-reconnect callback hook, catch_up, reconcile batches."""

    def __init__(self, batches, *, connected=True, member=False):
        self.batches = list(batches)
        self.connected = connected
        self.member = member
        self.calls = []          # ordered: ("handler", n) / ("catch_up",) / ("iter", min_id, reverse)
        self.handlers = []
        self._reconnect_callback_orig = self._noop

    async def _noop(self):
        return None

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)

    def _setup_sender(self):
        self._sender = SimpleNamespace(_auto_reconnect_callback=self._noop)

    def is_connected(self):
        return self.connected

    async def connect(self):
        self.connected = True

    async def catch_up(self):
        self.calls.append(("catch_up",))

    def add_event_handler(self, callback, event_builder):
        self.handlers.append((callback, event_builder))
        self.calls.append(("handler", len(self.handlers)))

    async def __call__(self, request):
        if self.member:
            return True
        raise errors.UserNotParticipantError(request=None)

    async def trigger_native_reconnect(self):
        """Simulates Telethon's sender finishing an automatic reconnection."""
        await self._sender._auto_reconnect_callback()

    def iter_messages(self, entity, min_id=None, reverse=False, limit=None):
        self.calls.append(("iter", min_id, reverse))
        return self._iter()

    async def _iter(self):
        batch = self.batches.pop(0) if self.batches else []
        for m in batch:
            yield m


class FakeRunClientWithSender(FakeRunClient):
    def __init__(self, batches, **kw):
        super().__init__(batches, **kw)
        self._sender = SimpleNamespace(_auto_reconnect_callback=self._noop)


def test_run_loop_native_reconnect_ordering_and_final_reconcile():
    db = FakeLiveDB()
    db.messages[(111, 40)] = dict(text="base", published_at=NOW - timedelta(days=1),
                                  received_at=NOW, edited_at=None, deleted_at=None)
    entity = SimpleNamespace(id=111, username="allowed", title="Allowed")
    # startup reconcile (min 40) -> nothing; reconnect reconcile (min 40) -> 45(dup)+50(new);
    # final reconcile (min 50) -> 60(new)
    client = FakeRunClientWithSender([[]])
    printed = []
    settings = make_settings(live_catch_up_interval=0.0)
    collector = LiveCollector(client, db, settings, {111: entity}, {111: "@allowed"}, print_fn=printed.append)

    async def scenario():
        async def actor():
            await asyncio.sleep(0.1)
            now = datetime.now(timezone.utc)
            await collector.on_new_message(_event(marked(111), message=make_msg(45, "live one", date=now)))
            client.batches.extend([[make_msg(45, "live one", date=now), make_msg(50, date=now)],
                                   [make_msg(60, date=now)]])
            await asyncio.sleep(0.1)
            await client.trigger_native_reconnect()
        asyncio.create_task(actor())
        return await collector.run(duration=0.7)

    stats = asyncio.run(scenario())

    # handlers registered before the first native catch_up call
    order = [c[0] for c in client.calls]
    first_catch = order.index("catch_up")
    assert order[:first_catch] == ["handler", "handler", "handler"]
    # native reconnect detected via Telethon's auto_reconnect callback
    assert stats.reconnects == 1
    assert stats.membership == {"@allowed": "not-member"}
    # live delivery vs reconciliation kept separately
    assert stats.new_messages == 1
    assert stats.reconcile_runs == 3  # startup + reconnect + final
    assert stats.native_catch_up_calls == 3  # startup + reconnect + end
    assert stats.reconcile_new == 2          # msg 50 and 60 recovered
    assert stats.reconcile_duplicates == 1   # msg 45 was already stored by the live event
    assert stats.missed_recovered == 2       # 50 and 60 were published during the session
    assert "reconcile:reconnect" in printed[-1] or any("[reconcile:reconnect]" in p for p in printed)
    assert any("[reconcile:final]" in p for p in printed)
    # after reconnect reconcile the checkpoint is 50; after final it is 60
    assert db.live_state[111]["last_message_id"] == 60
    assert (111, 50) in db.messages and (111, 60) in db.messages
    assert any("[live] native reconnect finished" in p for p in printed)


class FakeMemberClient(FakeRunClientWithSender):
    def __init__(self, batches, **kw):
        super().__init__(batches, member=True, **kw)


def test_membership_check_states():
    entity = SimpleNamespace(id=111)
    assert asyncio.run(check_membership(FakeMemberClient([]), entity)) is True
    assert asyncio.run(check_membership(FakeRunClientWithSender([]), entity)) is False

    class Weird(FakeRunClientWithSender):
        async def __call__(self, request):
            raise RuntimeError("boom")

    assert asyncio.run(check_membership(Weird([]), entity)) is None


def test_api_request_counter_counts_calls_by_type():
    class ReqA:
        pass

    class ReqB:
        pass

    class DummyClient:
        async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
            return request

    dummy = DummyClient()
    counter = ApiRequestCounter()
    counter.install(dummy)
    assert counter.installed
    asyncio.run(dummy._call(None, ReqA()))
    asyncio.run(dummy._call(None, ReqA()))
    asyncio.run(dummy._call(None, ReqB()))
    assert counter.count == 3
    assert counter.by_type == {"ReqA": 2, "ReqB": 1}


def test_run_live_listen_resolves_sources_and_reports_resolution_errors():
    db = FakeLiveDB()
    printed = []

    class ResolveClient(FakeRunClientWithSender):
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
    assert stats.native_catch_up_calls >= 1


def test_live_settings_parsing_and_bool_validation():
    default_settings = Settings.from_env(environ=dict(BASE_ENV))
    assert default_settings.live_catch_up_interval == 0.0  # periodic reconciliation disabled by default
    assert default_settings.live_keep_previous_versions is False
    env = dict(BASE_ENV, LIVE_LISTEN_SECONDS="90", LIVE_CATCH_UP_LIMIT="40",
               LIVE_CATCH_UP_INTERVAL="5.5", LIVE_KEEP_PREVIOUS_VERSIONS="yes")
    settings = Settings.from_env(environ=env)
    assert settings.live_listen_seconds == 90
    assert settings.live_catch_up_limit == 40
    assert settings.live_catch_up_interval == 5.5
    assert settings.live_keep_previous_versions is True
    try:
        Settings.from_env(environ=dict(BASE_ENV, LIVE_KEEP_PREVIOUS_VERSIONS="maybe"))
        raised = False
    except ConfigError:
        raised = True
    assert raised
