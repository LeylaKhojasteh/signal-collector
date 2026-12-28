# signal-collector

A Python collector for Telegram trading channels. It reads messages through
Telethon (MTProto), extracts complete trading signals with rule-based parsing,
and stores raw messages and parsed signals in PostgreSQL.

This is a command-line tool and a local database. There is no web panel,
public API or automated trading.

## How it works

The collector uses a regular Telegram user session and a local SOCKS5 proxy.
Each channel flows through four stages: collect, clean, parse and store.

```mermaid
flowchart LR
    TG[Telegram channels] --> COL[Collector: history and live]
    COL --> RAW[Raw messages]
    RAW --> P[parse_signal: rule-based parser]
    P -->|complete signal| SIG[history_signals or live_signals]
    P -->|incomplete, ad, update or result| SKIP[Not stored as a signal]
```

1. **Connect to Telegram.** `login` creates a local user session; `check`
   verifies the connection and proxy.
2. **Collect older posts.** `collect-history` reads up to the requested number
   of messages per source and stores them in `history_messages`. Forwarded
   posts are skipped, and each channel keeps a checkpoint in
   `history_sync_state`.
3. **Watch live channels.** `listen` handles new messages, edits and deletions.
   The first time a channel is monitored, `live_started_at` is pinned; messages
   before it are history and everything at or after it is live. When the
   connection drops, the listener reconnects, runs Telethon's `catch_up` and
   scans recent history to recover missed messages.
4. **Parse each message.** The text is normalized and passed to `parse_signal()`.
   The parser returns either a complete signal, an incomplete parse, or a
   non-signal. Only complete signals are written to the signal tables, with the
   raw message text and parser version recorded. `extract-signals` can safely
   re-parse stored messages after a parser update.
5. **Stay separated.** History and live data live in separate tables, so a
   history backfill never overwrites a live observation or turns old posts into
   fresh signals. Live edits and deletions are stored as events and never
   rewrite the first parsed signal row.

## What counts as a signal

The parser is deterministic and rule-based: every number comes from the
message text, and nothing is invented. Numbers and labels are read from a
normalized copy of the post.

- **Required fields:** symbol, direction, entry, stop loss and at least one
  target. Messages missing a field stay incomplete and are not stored as
  signals.
- **Supported formats:** English and Persian templates, numbered entries and
  targets, multiple targets and stops, staged entries, `SET TP1/TP2/TP3`,
  `2nd ENTRY`, `Tp.`/`STOP` emoji layouts, scalping posts and symbols that start
  with a digit such as `1INCH` or `1000CAT`.
- **All markets count:** crypto, forex, metals and commodities are all valid.
  For example `SILVER (XAG)/USDT` is stored with symbol `XAG` and `EUR/CAD` with
  symbol `EUR`; a signal is never skipped just because it is not a
  cryptocurrency.
- **Ignored on purpose:** forwarded posts, channel results, profit/loss
  reports, ads, locked placeholders, trade updates, average-entry/new-entry
  updates, analyses and multi-scenario update posts.
- **Safety checks:** percentage values such as `stop 2%` are not stored as a
  price stop loss. Posts with levels that contradict the stated direction are
  kept but marked with warnings. When direction is not stated, it may be
  inferred from stop and target levels and marked with
  `side_inferred_from_levels`.

## Data layout

History and live data are stored in separate tables. The boundary for each
channel is `live_started_at`, which is set the first time that channel is
monitored and never changes.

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

A few rules keep the two sides separate:

- Messages published before `live_started_at` belong to history. Everything at
  or after it belongs to live.
- Reconciliation after a reconnect only writes pre-start messages to
  `history_messages`. Post-start messages found during the same check go to
  `live_messages` and are parsed into `live_signals`.
- Delete events and post-reconnect gap scans set `deleted_at` on both
  `live_messages` and `live_signals`. The message text is kept.
- `live_signals` keeps the first parsed version of a signal. Later edits are
  stored in `live_events` and do not change the existing signal row.
- Edits to pre-monitoring history messages are not compared with the stored
  history snapshot yet. That is planned for the hosted full-history phase.

Older versions of the project used `messages`, `message_versions`, `sync_state`
and `live_state`. Those tables may still exist in an existing local database as
legacy data, but the current code does not create, read or write them.

## Getting started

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

Other common commands:

```powershell
# Re-extract complete signals from stored messages (safe to run again)
.venv\Scripts\python.exe -m src.cli extract-signals --kind all

# Collect history for one or more sources
.venv\Scripts\python.exe -m src.cli collect-history --source CryptoBigStar_Signal --limit 1000

# Listen live for a fixed duration (seconds); 0 means until Ctrl+C
.venv\Scripts\python.exe -m src.cli listen --duration 7200 --source CryptoBigStar_Signal --source bananaleaks

# Run tests
.venv\Scripts\python.exe -m pytest -q
```

Before starting a listener, check that no other listener is already running:
one Telegram session must not be used by two processes at the same time.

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
- `tests/`: offline tests with fake Telegram and database objects

## Development workflow

There are 88 offline tests using fake Telegram and database objects.

Parser changes follow a strict safety workflow, recorded in `AGENTS.md`:

1. Save the current parser output for all saved samples as a baseline.
2. Add a narrow rule that activates only on its own marker or signature.
3. Re-parse every saved sample and compare output line by line with the
   baseline; reject or tighten any rule that breaks a previously correct
   signal.
4. Add a test for each new format next to regression tests for old formats.

## Data status (development, 2026-12-28)

This is still a local development snapshot, not a hosted production archive:

- 34 channels are joined and muted: 18 were reviewed on 2026-12-27 and are in
  the live setup; 16 more were joined on the evening of 2026-12-27 and reviewed
  on 2026-12-28. Ten earlier candidates (`suncrypto_trading_alerts`,
  `dongangfreesignals`, `cfday123`, `algotahlil`, `learn2tradectypto`,
  `climaxpy`, `CryptoSignalsCCK`, `whale_tank_crypto`,
  `freesignalscryptotrade`, `s101t`) were removed at the owner's request.
  `btc_tat` and `topsignal0_100` received parser fixes on 2026-12-28, followed
  by a full parser and code debug pass the same day.
  See [channels.md](channels.md) and [channel_review.md](channel_review.md).
- History was collected for all 34 active channels (up to 1,000 newest
  messages per source per run, forwarded messages skipped). The database holds
  28,659 history messages and 7,778 history signals in total, including
  earlier rows from legacy sources.
- The latest live monitoring run covered all 34 active sources with parser
  version 7 (2026-12-28). `live_signals` stores the first parsed version of
  each signal; duplicate copies that the channel later deletes are marked with
  `deleted_at`.
- Some channels, especially CryptoBigStar_Signal, need direction inferred from
  stop and target levels. Those rows carry `side_inferred_from_levels` in
  `warnings`.

## Known limitations

- A live event only shows what was received. The channel may have edited a
  message before first delivery, and history cannot restore earlier text or
  deleted content.
- Deletions during a full disconnect are found only inside the reconnection
  scan range. Older history deletions need a full rescan.
- Duplicate signals across channels or between spot and futures are not
  de-duplicated yet.
- Two edge cases are intentionally left alone because no active channel uses
  them: decimal prices written with a comma (`0,123`) and a trailing dot at the
  end of a number in multi-line posts.

See `docs/decisions/001-telegram-ingestion.md` for the Telegram ingestion
decision.
