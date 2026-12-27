# signal-collector

Collects Telegram trading-channel messages (MTProto via Telethon), extracts only
complete trading signals with a deterministic rule-based parser, and stores history
and live observations separately in PostgreSQL.

No web panel or public API exists yet; the project is currently a CLI collector
plus a PostgreSQL dataset.

## What works today (development checkpoint, 2026-12-27)

- **Telegram collection:** read-only user session, local SOCKS5 proxy support,
  history backfill with checkpoints, live listener with native `catch_up`,
  automatic reconnect, and history reconciliation after reconnect.
- **Signal extraction:** recognizes complete signals (entry, stop loss, targets,
  symbol, direction) including numbered targets, multiple entries/stops and several
  channel formats. Result updates, analyses, news, locked/placeholder posts and
  incomplete messages are never stored as signals.
- **Separated datasets:** `history_*` for messages published before a channel's
  monitoring start, `live_*` for messages published at/after that start.
- **Recovery during monitoring:** a message published during monitoring is restored
  into `live_messages` (and `live_signals` if complete) even after a connection gap.
- **Edits and deletions:** every observed edit/delete is kept in `live_events`;
  deleted live messages and signals are tagged via `deleted_at`.
- **Tests:** 69 offline tests (`pytest`).

## Code map

- `src/cli.py` - command-line entry points and plain-text summaries.
- `src/config.py` - `.env` loading and validation.
- `src/collectors/telegram.py` - Telethon client, login and connection helpers.
- `src/collectors/history.py` - read-only history backfill with checkpoints.
- `src/collectors/live.py` - live event handlers, reconnect and reconciliation.
- `src/database/postgres.py` - all SQL queries and table definitions.
- `src/database/bootstrap.py` - one-time local PostgreSQL setup.
- `src/extraction/parser.py` - rule-based signal parser.
- `src/extraction/models.py` - signal and parse result data structures.
- `src/extraction/normalize.py` - number and symbol normalization helpers.
- `src/extraction/pipeline.py` - stores parsed signals in the signal tables.
- `tests/` - offline unit tests with fake Telegram/DB objects.

## Storage separation

| Table | Content |
|---|---|
| `history_messages` | Raw messages (and the observed snapshot) published before the channel's monitoring start |
| `history_signals` | Complete signals extracted from `history_messages` |
| `live_messages` | Raw messages observed during monitoring |
| `live_signals` | Complete signals extracted from `live_messages`; `deleted_at` marks deleted ones |
| `live_events` | Edit and delete observations for live messages (full text snapshots with times) |
| `history_differences` | Where a live observation differs from the stored history snapshot |
| `recovery_state` | Per-channel live checkpoint (`last_message_id`) and pinned `live_started_at` |
| `history_sync_state` | Per-channel history backfill checkpoint |

- `live_started_at` is pinned once per channel the first time it is monitored and
  never moves. Messages with `published_at < live_started_at` belong to history;
  everything at/after it belongs to live.
- History reconciliation only writes pre-start messages to `history_messages`.
  Post-start messages found during reconciliation are written to `live_messages`
  and parsed immediately into `live_signals`.
- Delete events and post-reconnect gap scans set `deleted_at` on both
  `live_messages` and `live_signals`; the signal text itself is never erased.
- `live_signals` keeps the first complete interpretation of a message. Later edits
  are appended to `live_events` and are not applied to the existing signal row.
- Edits to pre-monitoring (history) messages are not yet compared with the stored
  history snapshot; that is planned for the hosted full-history phase.

The older `messages`, `message_versions`, `sync_state`, and `live_state` tables may
still exist in an existing local database as legacy data. The current code does not
create, read, or write them; new databases only get the tables listed above.

## Quick start

Requires Python 3.12+, `uv`, and PostgreSQL. Copy `.env.example` to `.env` and fill
in Telegram API credentials, phone, proxy and database URL (`.env` is git-ignored).

```powershell
uv sync
.venv\Scripts\python.exe -m src.cli login
.venv\Scripts\python.exe -m src.cli db-init
.venv\Scripts\python.exe -m src.cli check
.venv\Scripts\python.exe -m src.cli db-stats
```

Maintenance and collection commands:

```powershell
# Re-extract complete signals from stored messages (idempotent)
.venv\Scripts\python.exe -m src.cli extract-signals --kind all

# Collect history for one or more sources
.venv\Scripts\python.exe -m src.cli collect-history --source CryptoBigStar_Signal --limit 1000

# Live listener for a fixed duration (seconds); 0 = until Ctrl+C
.venv\Scripts\python.exe -m src.cli listen --duration 7200 --source CryptoBigStar_Signal --source bananaleaks

# Tests
.venv\Scripts\python.exe -m pytest -q
```

## Current dataset scope (development)

- 20 channels are joined and pinned to live monitoring (6 channels from
  2026-12-26 19:00 Tehran, 14 more from 20:08 Tehran); 26 of the 46 eligible
  channels are still pending careful joining.
- Full-lifetime history has **not** been collected yet. History currently covers a
  14-day evaluation window plus some older partial rows for a few of the first six
  channels, and it was collected while the laptop was running.
- Live monitoring has only been tested in limited windows (a 3-minute test, a
  2-hour overnight run and several restarts), not as an always-on service.
- `live_signals` stores the first observed version of a signal; `deleted_at` tags
  deleted ones (the first duplicate copy is normally deleted by the channel).
- Parsed signals carry a `parser_version` and `warnings` column. Some channels
  (notably CryptoBigStar_Signal) require direction to be inferred from stop/target
  levels and are flagged with `side_inferred_from_levels`.

## Known limitations

- Telegram sessions, local logs and `.env` are git-ignored; never commit them.
- A live observation is not proof of original publication: the message may have
  been edited before first delivery. History cannot reconstruct earlier text or
  recover deleted message content.
- Deletions during a full disconnect are detected only for message ids inside the
  reconnection scan range; older history deletions are not detectable without a
  full rescan.
- The listener is a single-user local process; production hosting, monitoring,
  backups and a web panel are planned for later phases.

See `docs/decisions/001-telegram-ingestion.md` for the Telegram ingestion decision.
