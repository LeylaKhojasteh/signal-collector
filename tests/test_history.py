"""Offline tests for the history backfill collector (fake Telethon client + fake database)."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from telethon import errors

from src.collectors.history import CollectResult, collect_history
from src.config import Settings
from src.database.postgres import SyncState

BASE_ENV = {"TELEGRAM_API_ID": "123456", "TELEGRAM_API_HASH": "test-hash-value"}
T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def make_settings(**overrides) -> Settings:
    settings = Settings.from_env(environ=dict(BASE_ENV))
    return replace(settings, **overrides) if overrides else settings


def make_msg(mid: int, text: str = "", edit_date=None, fwd_from=None):
    return SimpleNamespace(id=mid, text=text, date=T0 - timedelta(hours=mid), edit_date=edit_date,
                           fwd_from=fwd_from)


class FakeDB:
    def __init__(self):
        self.sources = {}
        self.messages = {}
        self.states = {}
        self.live_states = {}
        self.commits = 0
        self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def upsert_source(self, channel_id, username=None, title=None):
        self.sources[channel_id] = {"username": username, "title": title}

    def get_live_state(self, channel_id):
        live_started_at = self.live_states.get(channel_id)
        if live_started_at is None:
            return None
        return SimpleNamespace(live_started_at=live_started_at)

    def get_sync_state(self, channel_id):
        st = self.states.get(channel_id)
        if st is None:
            return None
        return SyncState(channel_id=channel_id, **st)

    def update_sync_state(self, channel_id, *, oldest_collected_id, newest_collected_id,
                          total_collected, status, last_error=None, synced_at=None):
        self.states[channel_id] = dict(
            oldest_collected_id=oldest_collected_id, newest_collected_id=newest_collected_id,
            total_collected=total_collected, last_synced_at=synced_at, status=status, last_error=last_error)

    def insert_history_messages(self, rows):
        inserted = 0
        for row in rows:
            key = (row.channel_id, row.message_id)
            if key not in self.messages:
                self.messages[key] = row
                inserted += 1
        return inserted

    def history_stats(self, channel_id):
        rows = [r for (cid, _mid), r in self.messages.items() if cid == channel_id]
        ids = [r.message_id for r in rows]
        return {"count": len(rows), "min_message_id": min(ids) if ids else None,
                "max_message_id": max(ids) if ids else None,
                "min_published_at": None, "max_published_at": None}


class FakeHistoryClient:
    def __init__(self, messages, *, channel_id=111, username="testchan", title="Test Channel",
                 entity_error=None, fail_after=None, fail_exc=None, ignore_offset=False,
                 fail_once=False, entity_override=None):
        self.messages = list(messages)
        self.channel_id = channel_id
        self.username = username
        self.title = title
        self.entity_error = entity_error
        self.fail_after = fail_after
        self.fail_exc = fail_exc
        self.ignore_offset = ignore_offset
        self.fail_once = fail_once
        self.entity_override = entity_override
        self._failed = False
        self.last_offset_id = None
        self.last_limit = None

    async def get_entity(self, source):
        if self.entity_error is not None:
            raise self.entity_error
        if self.entity_override is not None:
            return self.entity_override
        return SimpleNamespace(id=self.channel_id, username=self.username, title=self.title)

    def iter_messages(self, entity, limit=None, offset_id=0):
        self.last_offset_id = offset_id
        self.last_limit = limit
        return self._iter(limit=limit, offset_id=offset_id)

    async def _iter(self, limit=None, offset_id=0):
        items = [m for m in self.messages if m.id < offset_id] if (offset_id and not self.ignore_offset) else list(self.messages)
        yielded = 0
        for msg in items:
            if limit is not None and yielded >= limit:
                return
            if (
                self.fail_after is not None
                and yielded >= self.fail_after
                and (not self.fail_once or not self._failed)
            ):
                self._failed = True
                raise self.fail_exc
            yielded += 1
            yield msg


def test_collect_history_stores_all_fields_and_commits():
    msgs = [make_msg(5, "hello", edit_date=T0), make_msg(4, ""), make_msg(3, "x"), make_msg(2, "y"), make_msg(1, "z")]
    db = FakeDB()
    settings = make_settings(collect_batch_size=2)
    res = asyncio.run(collect_history(FakeHistoryClient(msgs), db, "@testchan", limit=10, settings=settings))
    assert isinstance(res, CollectResult)
    assert res.status == "complete" and res.complete is True and res.error is None
    assert (res.fetched, res.inserted, res.skipped_existing, res.total_in_db) == (5, 5, 0, 5)
    assert (res.oldest_stored_id, res.newest_stored_id) == (1, 5)
    assert res.channel_id == 111 and res.title == "Test Channel"
    assert db.sources == {111: {"username": "testchan", "title": "Test Channel"}}
    row = db.messages[(111, 5)]
    assert row.text == "hello" and row.published_at == msgs[0].date and row.edited_at == T0
    assert row.received_at is not None and row.received_at.tzinfo is not None
    assert db.messages[(111, 4)].text is None  # empty text stored as NULL
    assert db.states[111]["status"] == "complete"
    assert db.states[111]["oldest_collected_id"] == 1
    assert db.states[111]["total_collected"] == 5
    assert db.commits >= 4  # source upsert + 2 batch commits + final commit
    assert db.rollbacks == 0


def test_collect_history_resumes_from_oldest_and_skips_duplicates():
    db = FakeDB()
    # pretend a previous run stored newest messages 5 and 4
    db.messages[(111, 5)] = SimpleNamespace(message_id=5)
    db.messages[(111, 4)] = SimpleNamespace(message_id=4)
    db.states[111] = dict(oldest_collected_id=4, newest_collected_id=5, total_collected=2,
                          last_synced_at=None, status="ok", last_error=None)
    # server returns 4 again (duplicate) plus older 3,2,1
    client = FakeHistoryClient([make_msg(4), make_msg(3), make_msg(2), make_msg(1)], ignore_offset=True)
    res = asyncio.run(collect_history(client, db, "@testchan", limit=10, settings=make_settings()))
    assert client.last_offset_id == 4
    assert res.resumed_from_id == 4
    assert res.fetched == 4 and res.inserted == 3 and res.skipped_existing == 1
    assert res.total_in_db == 5
    assert res.oldest_stored_id == 1 and res.newest_stored_id == 5
    assert db.states[111]["status"] == "complete"


def test_collect_history_continues_after_connection_drop():
    msgs = [make_msg(i) for i in range(6, 0, -1)]
    db = FakeDB()
    settings = make_settings(collect_batch_size=2)
    failing = FakeHistoryClient(msgs, fail_after=2, fail_exc=ConnectionError("connection lost"))
    first = asyncio.run(collect_history(failing, db, "@testchan", limit=10, settings=settings))
    assert first.status == "error"
    assert "ConnectionError" in (first.error or "")
    assert first.inserted == 2
    assert db.states[111]["status"] == "error"
    assert db.states[111]["oldest_collected_id"] == 5  # committed batch 6,5 persisted
    assert db.states[111]["total_collected"] == 2
    assert db.rollbacks >= 1

    # reconnect: new client, same db -> resume from oldest stored id (5)
    resumed_client = FakeHistoryClient([m for m in msgs if m.id < 5])
    second = asyncio.run(collect_history(resumed_client, db, "@testchan", limit=10, settings=settings))
    assert resumed_client.last_offset_id == 5
    assert second.status == "complete"
    assert second.resumed_from_id == 5
    assert second.inserted == 4
    assert second.total_in_db == 6
    assert db.states[111]["oldest_collected_id"] == 1
    assert len(db.messages) == 6


def test_collect_history_waits_on_floodwait_and_resumes(monkeypatch):
    import src.collectors.history as history_module

    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(history_module.asyncio, "sleep", fake_sleep)
    client = FakeHistoryClient(
        [make_msg(3), make_msg(2), make_msg(1)], fail_after=0,
        fail_exc=errors.FloodWaitError(request=None, capture=7), fail_once=True,
    )
    db = FakeDB()
    res = asyncio.run(collect_history(client, db, "@testchan", limit=10, settings=make_settings()))
    assert res.status == "complete"
    assert slept == [8.0]
    assert sorted(mid for (_cid, mid) in db.messages) == [1, 2, 3]
    assert db.states[111]["status"] == "complete"


def test_collect_history_entity_error():
    client = FakeHistoryClient([], entity_error=errors.UsernameNotOccupiedError(request=None))
    db = FakeDB()
    res = asyncio.run(collect_history(client, db, "@ghost", limit=10, settings=make_settings()))
    assert res.status == "error" and "UsernameNotOccupiedError" in (res.error or "")
    assert res.channel_id is None
    assert db.sources == {}


def test_collect_history_respects_limit_and_marks_partial():
    msgs = [make_msg(i) for i in range(10, 0, -1)]
    db = FakeDB()
    client = FakeHistoryClient(msgs)
    res = asyncio.run(collect_history(client, db, "@testchan", limit=3, settings=make_settings(collect_batch_size=10)))
    assert client.last_limit == 3
    assert res.fetched == 3 and res.inserted == 3
    assert res.status == "partial" and res.complete is False
    assert sorted(mid for (_cid, mid) in db.messages) == [8, 9, 10]
    assert res.oldest_stored_id == 8 and res.newest_stored_id == 10
    assert db.states[111]["status"] == "partial"


def test_collect_history_full_ignores_limit_and_marks_complete():
    msgs = [make_msg(i) for i in range(5, 0, -1)]
    db = FakeDB()
    client = FakeHistoryClient(msgs)
    res = asyncio.run(collect_history(client, db, "@testchan", limit=2, full=True,
                                      settings=make_settings(collect_batch_size=2)))
    assert client.last_limit is None
    assert res.status == "complete" and res.complete is True
    assert res.inserted == 5 and len(db.messages) == 5
    assert db.states[111]["status"] == "complete"


def test_collect_history_already_complete_skips_network():
    db = FakeDB()
    db.messages.update({(111, 1): SimpleNamespace(message_id=1), (111, 2): SimpleNamespace(message_id=2)})
    db.states[111] = dict(oldest_collected_id=1, newest_collected_id=2, total_collected=2,
                          last_synced_at=None, status="complete", last_error=None)
    client = FakeHistoryClient([make_msg(1), make_msg(2)], fail_after=0,
                               fail_exc=AssertionError("should not fetch"))
    res = asyncio.run(collect_history(client, db, "@testchan", limit=10, settings=make_settings()))
    assert res.status == "already_complete" and res.complete is True
    assert res.fetched == 0 and res.total_in_db == 2
    assert client.last_limit is None


def test_collect_history_preserves_forwarded_raw_and_advances_checkpoint():
    msgs = [make_msg(4, "forwarded signal", fwd_from=object()), make_msg(3, "original"),
            make_msg(2, "another forwarded", fwd_from=object())]
    db = FakeDB()
    res = asyncio.run(collect_history(FakeHistoryClient(msgs), db, "@testchan", limit=10,
                                      settings=make_settings()))
    assert res.status == "complete"
    assert (res.fetched, res.inserted, res.skipped_forwarded, res.skipped_existing) == (3, 3, 2, 0)
    assert sorted(mid for (_cid, mid) in db.messages) == [2, 3, 4]
    assert db.messages[(111, 4)].is_forwarded is True
    assert db.messages[(111, 3)].is_forwarded is False
    assert res.oldest_stored_id == 2 and res.newest_stored_id == 4
    assert db.states[111]["oldest_collected_id"] == 2
    assert db.states[111]["newest_collected_id"] == 4
    assert db.states[111]["total_collected"] == 3


def test_collect_history_skips_posts_after_live_monitoring_started():
    msgs = [make_msg(3, "history before monitoring"), make_msg(2, "at live start"),
            make_msg(1, "after live start")]
    db = FakeDB()
    live_started_at = T0 - timedelta(hours=2)
    db.live_states[111] = live_started_at
    res = asyncio.run(collect_history(FakeHistoryClient(msgs), db, "@testchan", limit=10,
                                      settings=make_settings()))
    assert res.status == "complete"
    assert (res.fetched, res.inserted, res.skipped_live, res.skipped_existing) == (3, 1, 2, 0)
    assert sorted(mid for (_cid, mid) in db.messages) == [3]
    assert res.oldest_stored_id == 3 and res.newest_stored_id == 3
    assert db.states[111]["total_collected"] == 1
    assert db.states[111]["oldest_collected_id"] == 1
    assert db.states[111]["newest_collected_id"] == 3


def test_collect_history_rejects_non_channel_entity():
    db = FakeDB()
    client = FakeHistoryClient([make_msg(1)], entity_override=SimpleNamespace(id=111, first_name="User"))
    res = asyncio.run(collect_history(client, db, "@someone", limit=10, settings=make_settings()))
    assert res.status == "error" and "not a channel" in (res.error or "")
    assert db.messages == {}


def test_collect_history_prefers_raw_text():
    msg = make_msg(3, "formatted text")
    msg.raw_text = "original Unicode متن"
    db = FakeDB()
    res = asyncio.run(collect_history(FakeHistoryClient([msg]), db, "@testchan", limit=10,
                                      settings=make_settings()))
    assert res.status == "complete"
    assert db.messages[(111, 3)].text == "original Unicode متن"
