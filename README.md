# signal-collector

**English** | [فارسی](README.fa.md)

Python tool for collecting Telegram trading channels and extracting trading
signals with rule-based parsing. Raw messages and parsed signals are stored in
local PostgreSQL.

It is a command-line tool only. There is no web panel, public API or trading
integration yet.

## How it works

The collector uses a normal Telegram user account through Telethon and a local
SOCKS5 proxy.

```mermaid
flowchart LR
    TG[Telegram channels] --> COL[collect-history / listen]
    COL --> RAW[Saved messages]
    RAW --> P[parse_signal]
    P -->|complete| SIG[history_signals / live_signals]
    P -->|not a signal| SKIP[Skipped]
```

1. **Collect older posts.** `collect-history` downloads older messages for the
   allowed channels and stores them in `history_messages`. Each channel keeps
   a checkpoint in `history_sync_state`, so the next run continues where the
   last one stopped.
2. **Collect live posts.** `listen` handles new messages, edits and deletions.
   The first run sets `live_started_at` for each channel. If the connection
   drops, the listener reconnects, catches up on missed updates and checks
   recent history to fill any gap.
3. **Parse every message.** The text goes through `parse_signal()`, which
   returns a complete signal, an incomplete result or a non-signal. Only
   complete signals are stored, together with the raw text and parser version.
   After a parser change, `extract-signals` can re-parse stored messages.
4. **Keep history and live data apart.** Messages before `live_started_at`
   belong to history; messages at or after it belong to live. A history
   backfill never overwrites live data, and edits or deletions are recorded in
   `live_events` without changing the first stored signal.
5. **Skip forwarding.** Forwarded posts are ignored in history, live and
   recovery collection.

## What the parser reads

The parser is deterministic and rule-based. Numbers come from the message text
only; nothing is made up.

- A complete signal needs a symbol, direction, entry, stop loss and at least
  one target. Posts missing a field are counted as incomplete and not stored
  as signals.
- Supported formats include English, Persian and Russian templates, numbered
  entries and targets, multiple entries, stops and targets, staged entries,
  `SET TP1/TP2/TP3`, `2nd ENTRY`, `Tp.`/`STOP` emoji layouts, scalping posts
  and symbols that start with a digit such as `1INCH` or `1000CAT`.
- All markets count: crypto, forex, metals and commodities. For example,
  `SILVER (XAG)/USDT` is stored as `XAG` and `EUR/CAD` as `EUR`.
- Trade updates, average-entry updates, analysis posts, ads, locked
  placeholders, forwarded posts and multi-scenario updates are ignored. Result
  posts (profit/loss reports) usually have no stop loss, so they are not stored
  as signals.
- Percentage values such as `stop 2%` are not stored as a price stop loss.
  Posts with levels that contradict the stated direction are kept with a
  warning. If direction is missing, the parser may infer it from stop and
  target levels and marks the signal with `side_inferred_from_levels`.

## Data layout

History and live data are stored in separate tables. The boundary for each
channel is `live_started_at`, set the first time that channel is monitored and
never changed.

| Table | Content |
|---|---|
| `history_messages` | Raw messages published before the channel's monitoring start |
| `history_signals` | Complete signals extracted from `history_messages` |
| `live_messages` | Raw messages observed during monitoring |
| `live_signals` | Complete signals extracted from `live_messages`; `deleted_at` marks deleted ones |
| `live_events` | Observed edits and deletions for live messages, with full text and times |
| `history_differences` | Places where a live observation differs from the stored history snapshot |
| `recovery_state` | Per-channel live checkpoint (`last_message_id`) and pinned `live_started_at` |
| `history_sync_state` | Per-channel history backfill checkpoint |

Details that keep the two sides separate:

- Messages before `live_started_at` belong to history; everything from that
  moment on belongs to live.
- Reconciliation after a reconnect writes pre-start messages to
  `history_messages`. Messages published after the start go to `live_messages`
  and `live_signals`.
- Delete events and gap scans set `deleted_at` on `live_messages` and
  `live_signals`. The message text is kept.
- `live_signals` keeps the first parsed version of a signal. Later edits are
  stored in `live_events` only.
- Edits to history messages are not compared with the history snapshot yet.
  That is planned for the full-history phase.

Older versions of the project used `messages`, `message_versions`, `sync_state`
and `live_state`. These tables may still exist in an existing database, but the
current code does not read or write them.

## Setup

You need Python 3.12+, `uv` and PostgreSQL. Copy `.env.example` to `.env` and
fill in Telegram API credentials, phone, proxy and database URL. `.env` and
`sessions/` are ignored by Git.

```powershell
uv sync
.venv\Scripts\python.exe -m src.cli login
.venv\Scripts\python.exe -m src.cli db-init
.venv\Scripts\python.exe -m src.cli check
.venv\Scripts\python.exe -m src.cli db-stats
```

Common commands:

```powershell
# Re-extract complete signals from stored messages (safe to run again)
.venv\Scripts\python.exe -m src.cli extract-signals --kind all

# Collect history for one or more sources
.venv\Scripts\python.exe -m src.cli collect-history --source CryptoBigStar_Signal --limit 1000

# Listen live for a fixed number of seconds (0 = until Ctrl+C)
.venv\Scripts\python.exe -m src.cli listen --duration 7200 --source CryptoBigStar_Signal --source bananaleaks

# Run tests
.venv\Scripts\python.exe -m pytest -q
```

Do not run two listeners on the same Telegram session at the same time.

## Project layout

- `src/cli.py`: command-line entry points and plain-text output
- `src/config.py`: `.env` loading and validation
- `src/collectors/telegram.py`: Telethon client, login and connection helpers
- `src/collectors/history.py`: read-only history backfill with checkpoints
- `src/collectors/live.py`: live event handlers, reconnect and reconciliation
- `src/database/postgres.py`: table definitions and all SQL queries
- `src/database/bootstrap.py`: one-time local PostgreSQL setup
- `src/extraction/parser.py`: rule-based signal parser
- `src/extraction/models.py`: signal and parse result data structures
- `src/extraction/normalize.py`: number and symbol normalization helpers
- `src/extraction/pipeline.py`: stores parsed signals in the signal tables
- `src/extraction/dedupe.py`: finds copies and marks duplicate signal rows
- `tests/`: offline tests with fake Telegram and database objects

## Current status (2026-12-28)

- **Stage:** collecting and parsing signals works. History and a live run
  are done. Analysis tools, an API or a web panel are not built yet.
- **Channels:** 33 are joined and muted; all 33 are confirmed. `viachart_app`
  was removed on 2026-12-28 because it posted very few signals and its
  close-based format caused parser errors. `QualitySignalsChannel` is an
  official Crypto Quality Signals feed that posts about ten exchange copies
  of each setup; duplicate copies are now marked, leaving 95 unique setups.
  Some confirmed channels have small known notes, such as duplicate
  spot/futures posts in `zarrincrypto` or overlapping signals between
  `whalescircle` and `myc_crypto_signals`; these copies are now marked too.
- **How a channel gets confirmed:** most of its real signal posts parse
  correctly into symbol, direction, entry, stop loss and targets; it posts
  enough original signals; and it is not mostly forwards, ads, results or
  copied posts. Channels were rejected for low volume, too much forwarded or
  promotional content, copied signals, or prices written with mixed scales or
  units. Details are in [channels.md](channels.md) and
  [channel_review.md](channel_review.md).
- **Data:** 28,611 history messages and 7,772 history signals (6,786 unique),
  including older rows from legacy sources. Parser version 7. The last live
  run on 2026-12-28 covered all 34 channels joined at the time.
- **Duplicates:** duplicate copies are marked automatically and shown only
  once in the unique views; 986 history copies and 18 live copies were marked.
  Raw rows are kept, and `live_signals` still keeps the first parsed version of
  a signal.

## Known limitations

- Live collection only sees what Telegram delivers. A channel may edit a
  message before it is received, and history cannot restore earlier or deleted
  text.
- Deletions during a disconnect are found only inside the reconnection scan
  range. Older history deletions need a full rescan.
- Duplicate marking is conservative: same-channel copies are matched within
  one hour and a 1% level tolerance, so repeated posts days apart count as
  separate signals.
- Two edge cases are left alone because no active channel uses them: decimal
  prices written with a comma (`0,123`) and a trailing dot on a number in
  multi-line posts.

See `docs/decisions/001-telegram-ingestion.md` for the Telegram ingestion
decision.
