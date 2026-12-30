"""Offline tests for the separate full-history archive collector."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from telethon import errors

from src.collectors import archive_history as archive_mod
from src.collectors.archive_history import (
    ArchiveCollectResult,
    active_sources_from_channels_md,
    collect_archive_channel,
)
from src.config import Settings
from src.database.history_archive import ArchiveSyncState
from src.extraction.pipeline import extract_archive_signals

BASE_ENV = {"TELEGRAM_API_ID": "123456", "TELEGRAM_API_HASH": "test-hash-value"}
T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def make_settings(**overrides) -> Settings:
    settings = Settings.from_env(environ=dict(BASE_ENV))
    settings = replace(
        settings,
        history_archive_request_delay_seconds=0.0,
        probe_delay_seconds=0.0,
    )
    return replace(settings, **overrides) if overrides else settings


def make_msg(mid: int, text: str = "", edit_date=None, fwd_from=None):
    return SimpleNamespace(
        id=mid,
        text=text,
        date=T0 - timedelta(hours=mid),
        edit_date=edit_date,
        fwd_from=fwd_from,
    )


class FakeArchiveDB:
    def __init__(self):
        self.sources = {}
        self.messages = {}
        self.signals = {}
        self.states = {}
        self.commits = 0
        self.rollbacks = 0
        self.calls = []

    def commit(self):
        self.commits += 1
        self.calls.append("commit")

    def rollback(self):
        self.rollbacks += 1

    def upsert_source(self, channel_id, *, username=None, title=None):
        self.sources[channel_id] = {"username": username, "title": title}

    def get_sync_state(self, channel_id):
        st = self.states.get(channel_id)
        if st is None:
            return None
        return ArchiveSyncState(channel_id=channel_id, **st)

    def update_sync_state(self, channel_id, *, synced_at=None, **kwargs):
        row = dict(kwargs)
        row["last_synced_at"] = synced_at
        self.states[channel_id] = row

    def insert_archive_messages(self, rows):
        inserted = 0
        for row in rows:
            key = (row.channel_id, row.message_id)
            if key not in self.messages:
                self.messages[key] = row
                inserted += 1
        return inserted

    def insert_archive_signals(self, rows):
        inserted = 0
        for row in rows:
            key = (row["channel_id"], row["message_id"])
            if key not in self.signals:
                self.signals[key] = dict(row)
                inserted += 1
        return inserted

    def list_unprocessed_archive_messages(self, channel_id=None):
        out = []
        for (cid, mid), row in sorted(self.messages.items()):
            if channel_id is not None and cid != channel_id:
                continue
            if row.is_forwarded or not row.text or (cid, mid) in self.signals:
                continue
            out.append({"channel_id": cid, "message_id": mid, "text": row.text,
                        "published_at": row.published_at})
        return out


class FakeArchiveClient:
    def __init__(self, messages, *, channel_id=111, username="testchan",
                 title="Test Channel", floodwait_once=0, entity_error=None):
        self.messages = sorted(messages, key=lambda m: -m.id)
        self.channel_id = channel_id
        self.username = username
        self.title = title
        self.floodwait_once = floodwait_once
        self.entity_error = entity_error
        self.calls = []

    async def get_entity(self, source):
        if self.entity_error is not None:
            raise self.entity_error
        return SimpleNamespace(id=self.channel_id, username=self.username, title=self.title)

    async def get_messages(self, entity, limit=0, offset_id=0):
        self.calls.append((limit, offset_id))
        if limit == 0:
            return SimpleNamespace(total=len(self.messages))
        if self.floodwait_once > 0:
            self.floodwait_once -= 1
            raise errors.FloodWaitError(request=None, capture=3)
        items = [m for m in self.messages if not offset_id or m.id < offset_id]
        return items[:limit]


def test_active_sources_parsing(tmp_path):
    path = tmp_path / "channels.md"
    path.write_text(
        "## Reviewed\n\n1. `@Alpha`\n2. `MegaLodon Futures` (`1669847400`, no public username)\n",
        encoding="utf-8",
    )
    assert active_sources_from_channels_md(path) == ["Alpha", 1669847400]


def test_archive_collects_complete_history_and_flags_forwarded():
    msgs = [
        make_msg(5, "#BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 110"),
        make_msg(4, "", edit_date=T0),
        make_msg(3, "forwarded post", fwd_from=object()),
        make_msg(2, "some update"),
        make_msg(1, "first"),
    ]
    db = FakeArchiveDB()
    client = FakeArchiveClient(msgs)
    res = asyncio.run(collect_archive_channel(client, db, "@testchan", settings=make_settings(
        history_archive_page_size=2, history_archive_commit_size=3
    )))
    assert isinstance(res, ArchiveCollectResult)
    assert res.status == "complete" and res.error is None
    assert (res.fetched, res.stored, res.total_in_archive) == (5, 5, 5)
    assert res.pages_fetched == 3
    assert (res.oldest_id, res.newest_id) == (1, 5)
    assert res.telegram_total == 5
    assert len(db.messages) == 5
    assert db.messages[(111, 3)].is_forwarded is True
    assert db.messages[(111, 4)].is_forwarded is False
    assert db.messages[(111, 4)].text is None
    assert db.messages[(111, 4)].edited_at == T0
    assert db.states[111]["status"] == "complete"
    assert db.states[111]["oldest_collected_id"] == 1
    assert db.states[111]["total_collected"] == 5
    assert db.states[111]["completed_at"] is not None
    assert db.states[111]["started_at"] is not None
    assert db.commits >= 4
    assert db.rollbacks == 0


def test_archive_resumes_from_oldest_checkpoint_and_skips_complete():
    existing = [make_msg(5, "five"), make_msg(4, "four")]
    old_rows = [
        archive_mod._archive_row(111, m, T0) for m in existing
    ]
    db = FakeArchiveDB()
    for row in old_rows:
        db.messages[(111, row.message_id)] = row
    db.states[111] = dict(
        username="testchan", title="Test Channel", oldest_collected_id=4,
        newest_collected_id=5, total_collected=2, telegram_total=5, status="running",
        last_error=None, started_at=T0, last_synced_at=T0, completed_at=None,
    )
    all_msgs = existing + [make_msg(3, "three"), make_msg(2, "two"), make_msg(1, "one")]
    client = FakeArchiveClient(all_msgs)
    res = asyncio.run(collect_archive_channel(client, db, "@testchan", settings=make_settings(
        history_archive_page_size=2, history_archive_commit_size=2
    )))
    assert res.status == "complete"
    assert res.resumed_from_id == 4
    assert (res.fetched, res.stored, res.total_in_archive) == (3, 3, 5)
    assert (res.oldest_id, res.newest_id) == (1, 5)
    assert (2, 4) in client.calls
    assert len(db.messages) == 5
    assert db.states[111]["status"] == "complete"
    assert db.states[111]["completed_at"] is not None

    client2 = FakeArchiveClient(all_msgs)
    res2 = asyncio.run(collect_archive_channel(client2, db, "@testchan", settings=make_settings()))
    assert res2.status == "already_complete"
    assert res2.total_in_archive == 5
    assert client2.calls == []


def test_archive_retries_after_floodwait(monkeypatch):
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(archive_mod.asyncio, "sleep", fake_sleep)
    msgs = [make_msg(3, "c"), make_msg(2, "b"), make_msg(1, "a")]
    db = FakeArchiveDB()
    client = FakeArchiveClient(msgs, floodwait_once=1)
    res = asyncio.run(collect_archive_channel(client, db, "@testchan", settings=make_settings(
        history_archive_request_delay_seconds=1.0,
    )))
    assert res.status == "complete"
    assert res.fetched == 3
    assert len(db.messages) == 3
    assert 8.0 in slept  # FloodWait capture=3 + 5 seconds safety margin


def test_archive_error_is_recorded_and_resumable():
    db = FakeArchiveDB()
    client = FakeArchiveClient([make_msg(2, "b"), make_msg(1, "a")],
                               entity_error=errors.UsernameNotOccupiedError(request=None))
    res = asyncio.run(collect_archive_channel(client, db, "@missing", settings=make_settings()))
    assert res.status == "error"
    assert "UsernameNotOccupiedError" in (res.error or "")
    assert db.messages == {}


def test_extract_archive_signals_ignores_forwarded_and_stores_complete_signals():
    db = FakeArchiveDB()
    db.messages[(111, 3)] = archive_mod._archive_row(
        111, make_msg(3, "#ABC/USDT LONG\nEntry: 100\nSL: 90\nTP: 110"), T0
    )
    db.messages[(111, 2)] = archive_mod._archive_row(
        111, make_msg(2, "#ABC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120", fwd_from=object()), T0
    )
    db.messages[(111, 1)] = archive_mod._archive_row(111, make_msg(1, "just a note"), T0)
    stats = extract_archive_signals(db)
    assert stats.scanned == 2 and stats.signals == 1 and stats.inserted == 1
    assert list(db.signals) == [(111, 3)]
    assert db.signals[(111, 3)]["symbol"] == "ABC"
    # Second run does not duplicate anything (non-signal note is re-checked).
    stats2 = extract_archive_signals(db)
    assert stats2.signals == 0 and stats2.inserted == 0
    assert len(db.signals) == 1
