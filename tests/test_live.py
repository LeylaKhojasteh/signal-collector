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
from src.config import Settings
from src.database.postgres import LiveState, MessageRow

BASE_ENV = {"TELEGRAM_API_ID": "123456", "TELEGRAM_API_HASH": "test-hash-value"}
NOW = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)
UNICODE_TEXT = "سیگنال خرید ✅ LONG BTC/USDT Entry 50000 TP1 51000 SL 49000"


def make_settings(**overrides) -> Settings:
    settings = Settings.from_env(environ=dict(BASE_ENV))
    return replace(settings, **overrides) if overrides else settings


def make_msg(mid: int, text: str = "", date=None, edit_date=None, fwd_from=None):
    return SimpleNamespace(id=mid, text=text, date=date or (NOW - timedelta(seconds=1)),
                           edit_date=edit_date, fwd_from=fwd_from)


def marked(cid: int) -> int:
    return -1000000000000 - cid


class FakeLiveDB:
    def __init__(self):
        self.messages = {}   # live messages
        self.history = {}
        self.events = []
        self.differences = []
        self.signals = {}
        self.sources = {}
        self.live_state = {}  # cid -> dict
        self.commits = 0
        self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def insert_live_message(self, row):
        key = (row.channel_id, row.message_id)
        if key in self.messages:
            return False
        self.messages[key] = dict(
            text=row.text, published_at=row.published_at,
            received_at=row.received_at, edited_at=row.edited_at,
            deleted_at=None, is_forwarded=getattr(row, "is_forwarded", False),
            origin=getattr(row, "origin", "live_observed"),
        )
        return True

    def get_live_message(self, channel_id, message_id):
        return self.messages.get((channel_id, message_id))

    def get_history_message(self, channel_id, message_id):
        row = self.history.get((channel_id, message_id))
        return ({"text": row.text, "published_at": row.published_at, "edited_at": row.edited_at}
                if row else None)

    def insert_history_messages(self, rows, *, origin="backfill"):
        inserted = 0
        for row in rows:
            key = (row.channel_id, row.message_id)
            if key not in self.history:
                self.history[key] = row
                inserted += 1
        return inserted

    def update_history_message(self, channel_id, message_id, *, text, edited_at=None):
        row = self.history.get((channel_id, message_id))
        if row is None:
            return False
        self.history[(channel_id, message_id)] = type(row)(
            channel_id=row.channel_id, message_id=row.message_id, text=text,
            published_at=row.published_at, received_at=row.received_at,
            edited_at=edited_at or row.edited_at,
            is_forwarded=getattr(row, "is_forwarded", False),
            origin=getattr(row, "origin", "backfill"),
        )
        return True

    def insert_live_signal(self, row):
        key = (row["channel_id"], row["message_id"])
        if key in self.signals:
            return False
        self.signals[key] = dict(row, deleted_at=None)
        return True

    def mark_live_deleted(self, channel_id, message_ids, *, deleted_at):
        marked = 0
        for mid in message_ids:
            mid = int(mid)
            row = self.messages.get((channel_id, mid))
            if row is not None:
                if row.get("deleted_at") is None:
                    row["deleted_at"] = deleted_at
                marked += 1
            sig = self.signals.get((channel_id, mid))
            if sig is not None and sig.get("deleted_at") is None:
                sig["deleted_at"] = deleted_at
        return marked

    def list_live_message_ids(self, channel_id, *, after_id, upto_id):
        return sorted(mid for (cid, mid), row in self.messages.items()
                      if cid == channel_id and after_id < mid <= upto_id
                      and row.get("deleted_at") is None)

    def add_live_event(self, channel_id, message_id, **kwargs):
        event = dict(channel_id=channel_id, message_id=message_id, **kwargs)
        for existing in self.events:
            if (
                existing.get("channel_id") == channel_id
                and existing.get("message_id") == message_id
                and existing.get("kind") == event.get("kind")
                and existing.get("text") == event.get("text")
                and existing.get("edited_at") == event.get("edited_at")
            ):
                return
        self.events.append(event)

    def record_history_difference(self, channel_id, message_id, **kwargs):
        self.differences.append(dict(channel_id=channel_id, message_id=message_id, **kwargs))

    def get_live_state(self, channel_id):
        st = self.live_state.get(channel_id)
        if st is None:
            return None
        return LiveState(channel_id=channel_id, **st)

    def ensure_live_started(self, channel_id, started_at):
        st = self.live_state.setdefault(channel_id, dict(
            last_message_id=None, last_event_at=None, caught_up_at=None,
            events_total=0, status=None, last_error=None, updated_at=NOW,
            live_started_at=None))
        if st.get("live_started_at") is None:
            st["live_started_at"] = started_at

    def upsert_live_state(self, channel_id, *, last_message_id, last_event_at, caught_up_at,
                          events_total, status, last_error=None, live_started_at=None):
        prev = self.live_state.get(channel_id) or {}
        self.live_state[channel_id] = dict(
            last_message_id=last_message_id, last_event_at=last_event_at,
            caught_up_at=caught_up_at, events_total=events_total,
            status=status, last_error=last_error, updated_at=NOW,
            live_started_at=prev.get("live_started_at") or live_started_at)

    def ensure_schema(self):
        pass

    def upsert_source(self, channel_id, username=None, title=None):
        self.sources[channel_id] = (username, title)


def test_live_new_signal_is_stored_in_live_signals_table():
    db = FakeLiveDB()
    settings = make_settings()
    process_new_message(db, 111, make_msg(200, UNICODE_TEXT, date=NOW), settings=settings, now=NOW)
    row = db.signals[(111, 200)]
    assert row["symbol"] == "BTC" and row["side"] == "LONG"
    assert row["entries"] == [50000.0] and row["stop_loss"] == 49000.0
    assert [t["value"] for t in row["targets"]] == [51000.0]

    # A result update is not stored as a signal.
    process_new_message(db, 111, make_msg(201, "#BTC/USDT Take-Profit target 1 ✅ Profit: 5%"),
                        settings=settings, now=NOW)
    assert (111, 201) not in db.signals

    # A message completed by an edit becomes a live signal as well.
    process_new_message(db, 111, make_msg(202, "setup pending"), settings=settings, now=NOW)
    assert (111, 202) not in db.signals
    process_edited_message(db, 111, make_msg(202, UNICODE_TEXT, date=NOW, edit_date=NOW),
                           settings=settings, now=NOW)
    assert (111, 202) in db.signals


def test_process_new_message_stores_unicode_and_detects_duplicates():
    db = FakeLiveDB()
    stats = LiveStats(started_at=NOW)
    msg = make_msg(100, UNICODE_TEXT, date=NOW - timedelta(seconds=1.5))
    assert process_new_message(db, 111, msg, settings=make_settings(), stats=stats, now=NOW) is True
    row = db.messages[(111, 100)]
    assert row["text"] == UNICODE_TEXT  # original Unicode kept
    assert db.live_state[111]["events_total"] == 1
    # live events must NOT advance the recovery checkpoint
    assert db.live_state[111]["last_message_id"] is None
    assert stats.new_messages == 1
    assert 1.4 <= stats.latencies[0] <= 1.6

    assert process_new_message(db, 111, msg, settings=make_settings(), stats=stats, now=NOW) is False
    assert stats.duplicates_skipped == 1 and stats.new_messages == 1
    assert len(db.messages) == 1
    assert db.live_state[111]["events_total"] == 1

    # reconciliation path (advance_checkpoint=True) moves the checkpoint
    assert process_new_message(db, 111, make_msg(101, "reconciled"), settings=make_settings(),
                               stats=None, now=NOW, reason="catch_up", advance_checkpoint=True) is True
    assert db.live_state[111]["last_message_id"] == 101


def test_forwarded_messages_are_stored_raw_but_never_signals():
    db = FakeLiveDB()
    settings = make_settings()
    stats = LiveStats(started_at=NOW)
    fwd = make_msg(10, UNICODE_TEXT, date=NOW, fwd_from=object())
    assert process_new_message(db, 111, fwd, settings=settings, stats=stats, now=NOW) is True
    assert db.messages[(111, 10)]["is_forwarded"] is True
    assert db.signals == {}
    assert stats.forwarded_skipped == 1

    process_edited_message(db, 111, make_msg(10, UNICODE_TEXT, edit_date=NOW, fwd_from=object()),
                           settings=settings, stats=stats, now=NOW)
    assert db.events == [] and db.signals == {}
    assert stats.forwarded_skipped == 2

    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    collector = LiveCollector(None, db, settings, {111: entity}, print_fn=lambda _line: None)
    asyncio.run(collector.on_new_message(_event(marked(111), message=make_msg(
        12, UNICODE_TEXT, date=NOW, fwd_from=object()))))
    assert (111, 12) in db.messages and db.messages[(111, 12)]["is_forwarded"] is True
    assert db.signals == {}
    assert collector.stats.forwarded_skipped == 1

    db.ensure_live_started(111, NOW - timedelta(hours=1))
    db.live_state[111]["last_message_id"] = 20
    client = FakeReconcileClient([[
        make_msg(21, "original", date=NOW - timedelta(minutes=5)),
        make_msg(22, UNICODE_TEXT, date=NOW - timedelta(minutes=4), fwd_from=object()),
        make_msg(23, UNICODE_TEXT, date=NOW - timedelta(minutes=3)),
    ]])
    counts = asyncio.run(reconcile_source(client, db, entity, settings=settings, stats=stats))
    assert counts["live_new"] == 3 and counts["forwarded"] == 1 and counts["skipped"] == 0
    assert counts["last_id"] == 23 and db.live_state[111]["last_message_id"] == 23
    assert (111, 21) in db.messages and (111, 22) in db.messages and (111, 23) in db.messages
    assert db.messages[(111, 22)]["is_forwarded"] is True
    assert (111, 22) not in db.signals and (111, 23) in db.signals
    assert stats.forwarded_skipped == 3


def test_edit_and_delete_preserve_first_live_observation():
    db = FakeLiveDB()
    settings = make_settings()
    process_new_message(db, 111, make_msg(5, "old"), settings=settings, now=NOW)
    process_edited_message(db, 111, make_msg(5, "new", edit_date=NOW), settings=settings, now=NOW)
    process_edited_message(db, 111, make_msg(9, "unseen", edit_date=NOW), settings=settings, now=NOW)
    process_deleted_messages(db, 111, [5, 9], now=NOW)
    assert db.messages[(111, 5)]["text"] == "old"
    assert (111, 9) not in db.messages
    assert [(event["message_id"], event["kind"]) for event in db.events] == [(5, "edit"), (9, "edit"), (5, "delete"), (9, "delete")]
    assert db.events[0]["text"] == "new"


def test_delete_event_tags_live_signal_as_deleted():
    db = FakeLiveDB()
    process_new_message(db, 111, make_msg(300, UNICODE_TEXT, date=NOW),
                        settings=make_settings(), now=NOW)
    assert db.signals[(111, 300)]["deleted_at"] is None
    process_deleted_messages(db, 111, [300], now=NOW)
    assert db.messages[(111, 300)]["deleted_at"] == NOW
    assert db.signals[(111, 300)]["deleted_at"] == NOW


def test_reconcile_detects_messages_deleted_during_gap():
    db = FakeLiveDB()
    settings = make_settings()
    db.ensure_live_started(111, NOW - timedelta(hours=1))
    process_new_message(db, 111, make_msg(11, "kept", date=NOW - timedelta(minutes=5)),
                        settings=settings, now=NOW)
    process_new_message(db, 111, make_msg(12, UNICODE_TEXT, date=NOW - timedelta(minutes=4)),
                        settings=settings, now=NOW)
    process_new_message(db, 111, make_msg(13, "also kept", date=NOW - timedelta(minutes=3)),
                        settings=settings, now=NOW)
    db.live_state[111]["last_message_id"] = 10
    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    client = FakeReconcileClient([[
        make_msg(11, "kept", date=NOW - timedelta(minutes=5)),
        make_msg(13, "also kept", date=NOW - timedelta(minutes=3)),
    ]])
    counts = asyncio.run(reconcile_source(client, db, entity,
                                          settings=make_settings(live_catch_up_limit=50)))
    assert counts["deleted"] == 1
    assert db.messages[(111, 12)]["deleted_at"] is not None
    assert db.signals[(111, 12)]["deleted_at"] is not None
    assert db.messages[(111, 11)]["deleted_at"] is None
    assert [(e["message_id"], e["kind"]) for e in db.events] == [(12, "delete")]


def test_history_first_does_not_prevent_live_observation_or_hide_difference():
    db = FakeLiveDB()
    entity = SimpleNamespace(id=111)
    asyncio.run(reconcile_source(FakeReconcileClient([[make_msg(5, "history")]]), db, entity,
                                 settings=make_settings()))
    process_new_message(db, 111, make_msg(5, "live"), settings=make_settings(), now=NOW)
    assert db.messages[(111, 5)]["text"] == "live"
    assert db.history[(111, 5)].text == "history"
    assert db.differences[0]["live_text"] == "live"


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
    assert db.history[(111, 12)].text == "b"
    assert (111, 12) not in db.messages
    assert db.live_state[111]["last_message_id"] == 12
    assert db.live_state[111]["caught_up_at"] is not None
    assert stats.missed_recovered == 0  # no monitoring start pinned: rows are history, not session misses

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
    assert counts["deleted"] == 1
    assert db.messages[(111, 7)]["text"] == "old text"
    assert db.history[(111, 7)].text == "new text"
    assert db.differences[0]["history_text"] == "new text"
    # text of msg 9 is unrecoverable, but its absence from the gap range tags it deleted
    assert db.messages[(111, 9)]["deleted_at"] is not None
    assert (111, 9) not in db.history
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
    assert (111, 21) in db.history and (111, 22) in db.history and (111, 23) not in db.history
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
    assert db.messages[(111, 7)]["text"] == UNICODE_TEXT
    assert db.events[-1]["text"] == "edited text"
    assert collector.stats.edited_messages == 1
    asyncio.run(collector.on_message_deleted(_event(marked(111), deleted_ids=[7])))
    assert db.events[-1]["kind"] == "delete"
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
    assert stats.reconcile_new == 0          # nothing pre-monitoring to add to history
    assert stats.reconcile_live_new == 2     # msg 50 and 60 recovered into live
    assert stats.reconcile_duplicates == 1   # msg 45 was already stored by the live event
    assert stats.missed_recovered == 2       # 50 and 60 were published during the session
    assert "reconcile:reconnect" in printed[-1] or any("[reconcile:reconnect]" in p for p in printed)
    assert any("[reconcile:final]" in p for p in printed)
    # after reconnect reconcile the checkpoint is 50; after final it is 60
    assert db.live_state[111]["last_message_id"] == 60
    assert db.live_state[111]["live_started_at"] == stats.started_at
    assert (111, 50) in db.messages and (111, 60) in db.messages
    assert (111, 50) not in db.history and (111, 60) not in db.history
    assert any("[live] native reconnect finished" in p for p in printed)


def test_reconcile_routes_by_monitoring_start():
    db = FakeLiveDB()
    started = NOW - timedelta(hours=1)
    db.ensure_live_started(111, started)
    db.ensure_live_started(111, NOW)  # never moves once pinned
    assert db.live_state[111]["live_started_at"] == started
    db.live_state[111]["last_message_id"] = 10
    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    settings = make_settings(live_catch_up_limit=50)
    stats = LiveStats(started_at=NOW - timedelta(seconds=5))
    client = FakeReconcileClient([[
        make_msg(11, "old history", date=NOW - timedelta(hours=2)),
        make_msg(12, UNICODE_TEXT, date=NOW - timedelta(seconds=2)),
        make_msg(13, "target hit", date=NOW - timedelta(seconds=1)),
    ], []])
    counts = asyncio.run(reconcile_source(client, db, entity, settings=settings, stats=stats,
                                          session_window=(NOW - timedelta(seconds=5), NOW)))
    assert counts["new"] == 1 and counts["live_new"] == 2 and counts["skipped"] == 0
    assert (111, 11) in db.history and (111, 12) not in db.history and (111, 13) not in db.history
    assert (111, 12) in db.messages and (111, 13) in db.messages and (111, 11) not in db.messages
    assert (111, 12) in db.signals and (111, 13) not in db.signals
    assert stats.missed_recovered == 2
    assert db.live_state[111]["last_message_id"] == 13

    # A live message edited during a gap is recorded as a live edit, not copied to history.
    client2 = FakeReconcileClient([[make_msg(13, "changed target", date=NOW - timedelta(seconds=1),
                                             edit_date=NOW)]])
    counts2 = asyncio.run(reconcile_source(client2, db, entity, settings=settings, stats=stats))
    assert counts2["new"] == 0 and counts2["live_new"] == 0 and counts2["edits"] == 1
    assert db.events[-1]["message_id"] == 13 and db.events[-1]["kind"] == "edit"
    assert db.events[-1]["text"] == "changed target"
    assert (111, 13) not in db.history and db.messages[(111, 13)]["text"] == "target hit"


def test_reconcile_edit_can_complete_a_live_signal():
    db = FakeLiveDB()
    settings = make_settings()
    started = NOW - timedelta(hours=1)
    db.ensure_live_started(111, started)
    db.live_state[111]["last_message_id"] = 10
    process_new_message(
        db, 111, make_msg(11, "setup pending", date=NOW - timedelta(minutes=5)),
        settings=settings, now=NOW,
    )
    assert (111, 11) not in db.signals
    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    client = FakeReconcileClient([[
        make_msg(11, UNICODE_TEXT, date=NOW - timedelta(minutes=5), edit_date=NOW),
    ]])
    counts = asyncio.run(reconcile_source(client, db, entity, settings=settings))
    assert counts["edits"] == 1 and counts["live_new"] == 0
    assert db.events[-1]["message_id"] == 11 and db.events[-1]["kind"] == "edit"
    assert db.messages[(111, 11)]["text"] == "setup pending"
    assert (111, 11) in db.signals


def test_run_loop_retries_connect_after_native_reconnect_gives_up(monkeypatch):
    import src.collectors.live as live_module

    monkeypatch.setattr(live_module, "RECONNECT_RETRY_SECONDS", 0.05)

    class FlakyClient(FakeRunClientWithSender):
        def __init__(self, batches):
            super().__init__(batches)
            self.connect_calls = 0

        async def connect(self):
            self.connect_calls += 1
            if self.connect_calls == 1:
                raise ConnectionError("proxy down")
            self.connected = True

    db = FakeLiveDB()
    db.messages[(111, 40)] = dict(text="base", published_at=NOW - timedelta(days=1),
                                  received_at=NOW, edited_at=None, deleted_at=None)
    entity = SimpleNamespace(id=111, username="allowed", title="Allowed")
    client = FlakyClient([[]])
    printed = []
    settings = make_settings(live_catch_up_interval=0.0)
    collector = LiveCollector(client, db, settings, {111: entity}, {111: "@allowed"}, print_fn=printed.append)

    async def scenario():
        async def actor():
            await asyncio.sleep(0.05)
            client.connected = False
        asyncio.create_task(actor())
        return await collector.run(duration=0.8)

    stats = asyncio.run(scenario())

    assert client.connect_calls >= 2
    assert stats.reconnects == 1
    assert stats.native_catch_up_calls == 3  # startup + restored + final
    assert stats.reconcile_runs == 3  # startup + reconnect + final
    assert any("[live] connection restored" in p for p in printed)
    assert any("[error] reconnect failed" in p for p in printed)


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
    assert db.sources[777] == ("ok", "Ok")


def test_live_settings_parsing():
    default_settings = Settings.from_env(environ=dict(BASE_ENV))
    assert default_settings.live_catch_up_interval == 0.0  # periodic reconciliation disabled by default
    env = dict(BASE_ENV, LIVE_LISTEN_SECONDS="90", LIVE_CATCH_UP_LIMIT="40",
               LIVE_CATCH_UP_INTERVAL="5.5")
    settings = Settings.from_env(environ=env)
    assert settings.live_listen_seconds == 90
    assert settings.live_catch_up_limit == 40
    assert settings.live_catch_up_interval == 5.5

def test_old_message_replay_and_edit_never_enter_live_or_create_signal():
    db = FakeLiveDB()
    settings = make_settings()
    started = NOW - timedelta(hours=1)
    db.ensure_live_started(111, started)
    old_published = NOW - timedelta(hours=2)
    old_msg = make_msg(50, "old history text", date=old_published)
    db.insert_history_messages([MessageRow(
        channel_id=111, message_id=50, text="old history text",
        published_at=old_published, received_at=NOW, edited_at=None,
        is_forwarded=False, origin="backfill",
    )])
    stats = LiveStats(started_at=NOW)
    assert process_new_message(db, 111, old_msg, settings=settings, stats=stats, now=NOW) is False
    assert stats.routed_history == 1
    assert (111, 50) not in db.messages and (111, 50) not in db.signals

    process_edited_message(
        db, 111, make_msg(50, UNICODE_TEXT, date=old_published, edit_date=NOW),
        settings=settings, stats=stats, now=NOW,
    )
    assert (111, 50) not in db.messages and (111, 50) not in db.signals
    assert db.events == []
    assert db.history[(111, 50)].text == UNICODE_TEXT
    assert stats.routed_history == 2


def test_out_of_order_edit_does_not_create_orphan_live_signal():
    db = FakeLiveDB()
    process_edited_message(
        db, 111, make_msg(9, UNICODE_TEXT, date=NOW, edit_date=NOW),
        settings=make_settings(), now=NOW,
    )
    assert (111, 9) not in db.messages
    assert (111, 9) not in db.signals
    assert [(e["message_id"], e["kind"]) for e in db.events] == [(9, "edit")]


def test_repeated_delete_events_do_not_duplicate_evidence():
    db = FakeLiveDB()
    process_new_message(db, 111, make_msg(300, UNICODE_TEXT, date=NOW), settings=make_settings(), now=NOW)
    process_deleted_messages(db, 111, [300, 301], now=NOW)
    process_deleted_messages(db, 111, [300, 301], now=NOW)
    assert [(e["message_id"], e["kind"]) for e in db.events] == [(300, "delete"), (301, "delete")]
    assert db.messages[(111, 300)]["deleted_at"] == NOW


def test_truncated_reconciliation_is_not_marked_caught_up(monkeypatch):
    import src.collectors.live as live_module

    monkeypatch.setattr(live_module, "MAX_RECONCILE_PAGES", 1)
    db = FakeLiveDB()
    process_new_message(db, 111, make_msg(10, "base"), settings=make_settings(), now=NOW)
    db.live_state[111]["last_message_id"] = 10
    entity = SimpleNamespace(id=111, username="chan", title="Chan")
    client = FakeReconcileClient([[make_msg(11, "a"), make_msg(12, "b")], [make_msg(13, "c")]])
    counts = asyncio.run(reconcile_source(client, db, entity, settings=make_settings(live_catch_up_limit=2)))
    assert counts["truncated"] is True
    assert counts["last_id"] == 12
    assert db.live_state[111]["last_message_id"] == 12
    assert db.live_state[111]["caught_up_at"] is None
    assert db.live_state[111]["status"] == "truncated"

    client2 = FakeReconcileClient([[make_msg(13, "c")]])
    counts2 = asyncio.run(reconcile_source(client2, db, entity, settings=make_settings(live_catch_up_limit=2)))
    assert counts2["truncated"] is False
    assert counts2["new"] == 1
    assert db.live_state[111]["last_message_id"] == 13
    assert db.live_state[111]["caught_up_at"] is not None
    assert db.live_state[111]["status"] == "ok"


def test_native_catch_up_waits_for_async_update_dispatch(monkeypatch):
    import src.collectors.live as live_module

    monkeypatch.setattr(live_module, "UPDATE_IDLE_STABLE_SECONDS", 0.02)
    monkeypatch.setattr(live_module, "UPDATE_POLL_SECONDS", 0.01)

    db = FakeLiveDB()
    entity = SimpleNamespace(id=111, username="allowed", title="Allowed")

    class AsyncUpdateClient(FakeRunClientWithSender):
        def __init__(self):
            super().__init__([])
            self._updates_queue = asyncio.Queue()
            self._message_box = SimpleNamespace(getting_diff_for=set())
            self._event_handler_tasks = set()

        async def catch_up(self):
            self.calls.append(("catch_up",))
            await self._updates_queue.put("UpdatesTooLong")

        async def process_later(self):
            await asyncio.sleep(0.08)
            while not self._updates_queue.empty():
                self._updates_queue.get_nowait()

    async def scenario():
        client = AsyncUpdateClient()
        collector = LiveCollector(client, db, make_settings(), {111: entity}, print_fn=lambda _: None)
        task = asyncio.create_task(client.process_later())
        await collector.native_catch_up()
        done_before = task.done()
        await task
        return done_before, collector.stats

    done_before, stats = asyncio.run(scenario())
    assert done_before is True
    assert stats.native_catch_up_calls == 1
    assert stats.errors == []


def test_graceful_shutdown_runs_final_reconcile_and_returns_stats():
    db = FakeLiveDB()
    entity = SimpleNamespace(id=111, username="allowed", title="Allowed")
    client = FakeRunClientWithSender([[]])
    settings = make_settings(live_catch_up_interval=0.0)
    printed = []
    collector = LiveCollector(client, db, settings, {111: entity}, {111: "@allowed"}, print_fn=printed.append)

    async def scenario():
        task = asyncio.create_task(collector.run(duration=0))
        await asyncio.sleep(0.1)
        task.cancel()
        return await task

    stats = asyncio.run(scenario())
    assert stats.interrupted is True
    assert stats.ended_at is not None
    assert stats.reconcile_runs == 2  # startup + final
    assert stats.native_catch_up_calls == 2
    assert db.live_state[111] is not None
    assert any("shutdown requested" in line for line in printed)


def test_live_uses_raw_text_when_available():
    db = FakeLiveDB()
    msg = make_msg(77, UNICODE_TEXT, date=NOW)
    msg.raw_text = "original raw Telegram text"
    process_new_message(db, 111, msg, settings=make_settings(), now=NOW)
    assert db.messages[(111, 77)]["text"] == "original raw Telegram text"


def test_private_chat_with_same_numeric_id_as_allowed_channel_is_ignored():
    db = FakeLiveDB()
    entity = SimpleNamespace(id=111, username="allowed", title="Allowed")
    collector = LiveCollector(None, db, make_settings(), {111: entity}, print_fn=lambda _: None)
    asyncio.run(collector.on_new_message(_event(111, message=make_msg(1, "private"))))
    assert db.messages == {}
    assert collector.stats.ignored_events == 1
