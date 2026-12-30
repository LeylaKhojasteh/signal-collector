# signal-collector

**English** | [فارسی](README.fa.md)

Python tool for collecting Telegram trading channels and extracting trading
signals with a rule-based parser. Raw messages and parsed signals are stored in
local PostgreSQL.

It is a command-line tool only. There is no web panel, public API or trading
integration yet.

## How it works

The collector uses a normal Telegram user account through Telethon and a local
SOCKS5 proxy. Only one process may open the project session at a time; a
process-level lock enforces this.

```mermaid
flowchart LR
    TG[Telegram channels] --> H[History Collector]
    TG --> L[Live Collector]
    H --> HM[history_messages]
    HM --> P[parse_signal]
    P -->|valid signal| HS[history_signals]
    L --> LM[live_messages + live_events]
    LM --> P
    P -->|valid signal| LS[live_signals]
```

The project has exactly two logical signal datasets, separated by each
channel's immutable `live_started_at`:

- **HISTORY** — accessible messages published before the monitoring boundary,
  including forwarded raw messages, and their extracted signals.
- **LIVE** — messages published from the boundary onward, their extracted
  signals and observed edit/delete evidence. Archived messages recovered later
  are marked with `origin = 'archive_recovered'` rather than treated as
  first-hand live observations.

Main steps:

1. **Collect history.** `channels.md` is the single authoritative active source
   list. `collect-history --full` reads from newest to oldest until Telegram's
   iterator ends, skipping messages at/after `live_started_at`. Batches and
   `history_sync_state` commit together; the next run resumes from the oldest
   fetched message id. Status is `complete` only after natural exhaustion,
   `partial` when a limit is reached, and `error` on failure. FloodWait pauses
   and resumes from the last committed checkpoint. Forwarded raw messages are
   stored with `is_forwarded = TRUE` and never parsed as signals.
2. **Collect live data.** `listen` pins `live_started_at` once per channel and
   handles new messages, edits and deletions. Handlers are registered before
   Telethon catch-up is enabled. After `client.catch_up()` the listener waits
   for Telethon's asynchronous difference processing to drain before
   reconciling. Reconnects and graceful shutdown run catch-up and
   reconciliation. Truncated reconciliation is never reported as caught up.
3. **Parse and validate inside the parser.** `parse_signal()` normalizes,
   extracts, validates and classifies in one step. Only complete, unambiguous
   signals enter signal tables. Missing entry instructions, conditional or
   contradictory levels, mixed price/percent targets, ambiguous decimal commas,
   result/update posts and invalid prices are rejected with reasons stored on
   the message (`parse_status`, `parse_reasons`, `parser_version`).
4. **Versioned re-extraction.** `extract-signals` reprocesses messages from
   stored raw data when the parser version changes. It reports newly accepted,
   corrected and newly rejected signals and supports `--dry-run`. Historical
   derived signals are updated safely; raw history messages stay intact. Live
   observation rows are never rewritten: corrected live interpretations are
   stored in `reparsed_*` columns and newly derived live signals are marked
   `signal_origin = 'reparsed'` with availability time at re-extraction.
5. **Deduplication.** Duplicate/similarity marking uses full instrument identity
   (base, quote, market type, asset class), side, entry type, entries, stops,
   extra stops, target values and target units, within 1 hour on the same
   channel or 24 hours across channels. Matching is direct to canonical rows
   only (no unsafe transitive chains). Exact copies and probable near
   similarities have separate reasons; near rows stay visible in unique views.
   Posts with an explicit re-entry/repeat-opportunity marker stay canonical
   instead of being collapsed into an earlier equal post. New live signals
   refresh only a local neighborhood instead of rescanning the whole table.
   Live deduplication reads the effective accepted interpretation, not obsolete
   response columns.
6. **Legacy archive consolidation.** Full-history collection now lives in the
   normal History Collector. The old `history_archive` schema is retained only
   for verification and rollback and is not used by any operational path.
   `migrate-archive --dry-run` previews consolidation and `--apply` backs up the
   database first, records conflicts in audit tables, and never overwrites
   verified live observations. Consolidation was applied on 2026-12-30; the
   legacy schema was not dropped and awaits separate owner approval.

## What the parser reads

The parser is deterministic and rule-based; numbers come only from the message
text.

- A complete signal needs an instrument, direction, an entry (price or an
  explicit market entry), a numeric stop loss and at least one price or
  percentage target. Missing fields are `INCOMPLETE`; ads/result updates and
  messages with no signal fields are `NON_SIGNAL`.
- Supported formats include English, Persian and Russian templates, numbered
  entries/targets, staged entries, zones, `SET TP1/TP2/TP3`, `2nd ENTRY`,
  `Tp.`/`STOP` emoji layouts, scalping posts and digit-leading symbols such as
  `1INCH` or `1000CAT`.
- Instrument identity is preserved separately from the display symbol:
  `symbol`, `base_asset`, `quote_asset`, `market_type` (`SPOT`, `FUTURES`,
  `PERPETUAL`), `asset_class` (`CRYPTO`, `FOREX`, `METAL`, `COMMODITY`),
  `exchange` (only when explicitly stated) and deterministic `instrument_key`.
  `BTC/USD` and `BTC/USDT`, `EUR/USD` and `EUR/CAD`, and spot/futures/perpetual
  contracts remain distinct.
- Conditional entries, stops or targets are rejected instead of guessed. A
  missing entry is not silently turned into a market entry; `Entry: market`,
  `Entry: instant` and Russian `Вход: по рынку` are explicit market entries.
- Contradictory levels (for example a long stop above entry) are rejected.
  Price and percentage targets are never mixed silently; target annotations in
  parentheses such as `0.4765 (5.15%)` stay price targets.
- `0,123` is read as `0.123`; ambiguous comma forms such as `12,5` are
  rejected rather than rescaled. Decimal thousands such as `1,856` are
  stripped. Zero, negative and non-finite prices are invalid.
- If direction is absent, the parser may infer it from unambiguous stop/target
  levels and marks `side_inferred_from_levels`. Explicit market entries without
  a reference price and percentage-only targets are accepted with warnings.
  Signals missing quote currency, asset class or market type are kept with NULL
  fields and flagged with `missing_quote_currency`, `missing_asset_class` or
  `missing_market_type`; stop-management instructions such as moving the stop
  to breakeven are flagged with `conditional_stop_management_unmodeled` rather
  than silently modeled. Markdown emphasis/code markers are normalized for
  matching without changing stored raw text; placeholder exchange labels
  (`ALL`, `ANY`, `FUTURES`, `ENTRY`) are never stored as venues.

### Binance benchmark policy

These approved rules define the benchmark for future market-data and backtesting
work; they do not change stored signals:

- Binance is the benchmark price exchange for CRYPTO signals.
- Binance Futures is the default benchmark market for CRYPTO when no market type
  is explicitly specified.
- Explicit Spot signals use Binance Spot.
- Explicit contract, perpetual or other market specifications are respected.
- Original extracted `exchange` and `market_type` metadata stay unchanged; they
  record what the message states, not the benchmark venue.
- Unavailable or incompatible Binance instruments must not be silently
  substituted or converted; they need explicit handling or exclusion.
- Non-crypto instruments (forex, metals, commodities) require separate
  price-data sources and are outside this benchmark.

`CRYPTO_BENCHMARK_EXCHANGE` defaults to `BINANCE`, and
`Settings.benchmark_exchange_for(asset_class)` returns the configured venue only
for CRYPTO. No exchange-mapping service or database table is used, and historical
signals are not rewritten or re-extracted merely to apply this policy. Spot,
futures and perpetual markets stay distinct, and `BTC/USD` is not converted to
`BTC/USDT` or mapped to another asset.

## Data layout

| Table | Content |
|---|---|
| `history_messages` | Raw messages before `live_started_at`, including forwarded rows (`is_forwarded`) and parse metadata |
| `history_signals` | Valid signals derived from history, including instrument fields and `signal_available_at` |
| `live_messages` | Raw messages observed during monitoring; `origin` distinguishes live/reconcile/archive-recovered rows |
| `live_signals` | Original live signal observations; `reparsed_*` stores corrected interpretations without overwriting them |
| `live_events` | Observed edits and deletions, including evidence for deleted ids not yet received |
| `history_differences` | Places where a live observation differs from a stored history snapshot |
| `recovery_state` | Per-channel live checkpoint (`last_message_id`, `caught_up_at`, status) and pinned `live_started_at` |
| `history_sync_state` | Per-channel history checkpoint and verified completion status |

Older versions used `messages`, `message_versions`, `sync_state` and `live_state`; the current code does not touch them.

## Setup

Requires Python 3.12+, `uv` and PostgreSQL. Copy `.env.example` to `.env` and fill in Telegram API credentials, phone, proxy and database URL. `.env`, `sessions/` and logs are ignored by Git.

```powershell
uv sync
.venv\Scripts\python.exe -m src.cli login
.venv\Scripts\python.exe -m src.cli db-init
.venv\Scripts\python.exe -m src.cli check
.venv\Scripts\python.exe -m src.cli db-stats
```

Common commands:

```powershell
# Preview parser re-extraction differences, then apply them (idempotent/resumable)
.venv\Scripts\python.exe -m src.cli extract-signals --kind all --dry-run
.venv\Scripts\python.exe -m src.cli extract-signals --kind all

# Collect all accessible history before live_started_at for channels.md sources
.venv\Scripts\python.exe -m src.cli collect-history --full

# Or limit one run for a specific source
.venv\Scripts\python.exe -m src.cli collect-history --source CryptoBigStar_Signal --limit 1000

# Listen live (0 = until Ctrl+C). Only one process can lock the session.
.venv\Scripts\python.exe -m src.cli listen --duration 7200

# Refresh exact/near duplicate marks
.venv\Scripts\python.exe -m src.cli dedupe-signals --kind all --dry-run

# Preview consolidation of legacy history_archive (read-only)
.venv\Scripts\python.exe -m src.cli migrate-archive --dry-run

# Run tests (offline + isolated-schema PostgreSQL integration tests)
.venv\Scripts\python.exe -m pytest -q
```

The legacy `history_archive` schema is not dropped automatically. Do not run
`migrate-archive --apply` without owner approval: it writes to the real
database and requires a backup.

## Project layout

- `src/cli.py`: commands and plain-text output
- `src/config.py`: `.env` loading and validation
- `src/sources.py`: active source list parsed from `channels.md`
- `src/collectors/telegram.py`: Telethon client, login, session lock, message/entity helpers
- `src/collectors/history.py`: resumable history backfill with full/partial/complete status
- `src/collectors/live.py`: live handlers, catch-up ordering, reconnect and reconciliation
- `src/database/postgres.py`: schema statements and SQL queries
- `src/database/bootstrap.py`: one-time local PostgreSQL setup
- `src/database/migration.py`: legacy archive consolidation and audit tables
- `src/extraction/parser.py`, `models.py`, `normalize.py`: parser and instrument identity
- `src/extraction/pipeline.py`: versioned extraction and message parse metadata
- `src/extraction/dedupe.py`: exact duplicate and near-similarity marking
- `tests/`: offline tests plus isolated temp-schema PostgreSQL tests

## Current status (2026-12-30)

- **Stage:** quality-validation audit, full Parser V10 re-extraction, final 150-message independent parser validation and final database integrity verification completed locally on 2026-12-30. Parser version 10. An initial stratified 316-message review across all 33 active archived sources was followed by 150 previously unreviewed messages (seed 20261231, all 33 sources; 80 accepted, 30 INCOMPLETE, 30 NON_SIGNAL, 10 empty).
- **Channels:** 33 confirmed active channels in `channels.md`; `sources` has 38 local source records including inactive/legacy entries.
- **HISTORY:** 996,741 raw messages (including forwarded rows) and 438,008 accepted Parser V10 signals (SIGNAL=438,008; INCOMPLETE=57,987; NON_SIGNAL=405,824; unparsed/forwarded/empty=94,922). V10 accepted 43,861 new signals and removed 21 previously accepted signals versus V9; 334,938 accepted signals were corrected and 522,999 scanned messages unchanged. All 438,008 history signals have `parser_version=10`.
- **LIVE:** 1,539 raw messages (408 `archive_recovered`) and 454 `live_signals` rows: 453 preserved original rows (`parser_version=8`) plus 1 new Parser V10 row (`signal_origin='reparsed'`). Parser-accepted interpretations: 445 (444 original rows + 1 new row); 4 rejected (2 INCOMPLETE, 2 NON_SIGNAL); 5 deleted/unprocessed; 1 accepted interpretation (`#MAGA` vs archive `#MAGMA`) carries `unresolved_symbol_conflict` and is excluded from eligible consumption. Eligible accepted: 444 (443 original rows + 1 new row). `reparsed_parser_version=10` on 448 rows; 6 rows have no reparsed result (5 deleted originals + 1 new row).
- **Deduplication (history):** 438,008 accepted; canonical-only `duplicate_of IS NULL`=327,106; exact-deduplicated (canonical + near-similarity)=351,571; exact duplicates=86,437; near similarities kept in unique views=24,465. Cross-channel duplicates=72,310 rows (63,410 exact, 8,900 near), preserving source rows.
- **Deduplication (live eligible accepted):** 444 accepted; canonical-only=397; exact-deduplicated=398; exact duplicates=46; near similarities kept=1.
- **Consumption view:** `unique_live_signals` returns only eligible accepted, non-deleted rows (excluding rejected, deleted and `unresolved_symbol_conflict` rows), with corrected fields from `reparsed_signal` for re-extracted live observations and raw fields for rows parsed directly by the current parser. Current view result: 398 rows (397 canonical + 1 near-similarity). `unique_history_signals` returns 351,571 rows (327,106 canonical + 24,465 near).
- **Timestamps:** all 334 original `live_observation` rows with missing `signal_available_at` are recovered from existing evidence (311 at `received_at`, 19 later at max edit-event recorded time, 4 later due to published_at 1s after local receipt); 0 acceptances pre-date publication. The 843 history signals with archive edited-at conflicts have availability clamped to the archive edit time and warning `archive_edit_conflict`. Newly corrected live interpretations keep re-extraction availability and are not backdated.
- **Instrument identity:** history quote NULL=2,729; asset_class NULL=2,685; market_type NULL=107,340; live eligible quote NULL=11, asset_class NULL=10, market_type NULL=354; 0 invalid exchange placeholders remain. Missing values are explicit NULLs plus eligibility warnings; Binance remains a separate benchmark setting only.
- **Backup:** `C:\Users\Lenovo\signal-collector-backups\pre_quality_validation_20261230_195343.dump` verified readable (`pg_restore --list` 136 entries, full stream zero stderr; SHA-256 stored beside it). Rollback notes are in `ROLLBACK_INSTRUCTIONS_quality_validation.txt`. The earlier archive-migration backup and legacy schema/tables remain untouched. A separate test restore was not performed because the project role lacks CREATEDB/superuser and no admin password was available.
- **Live monitoring:** collector untouched; zero Telegram API requests and no listener/session started in this stage. The listener is not running.
- **Tests:** 148 passed with `pytest -q`, including isolated-schema PostgreSQL integration tests.

## Known limitations

- Live collection sees only what Telegram delivers. A channel may edit a
  message before receipt, and old/deleted content cannot always be restored.
- Deletions during a disconnect are detected only inside the reconciliation
  scan range. Truncated scans stay uncaught-up and are reported as errors.
- `live_signals` keeps original observation evidence unchanged (except filling
  missing original `signal_available_at` from existing evidence). Corrected
  interpretations remain in `reparsed_signal`/`reparsed_status`; `unique_live_signals`
  is the active consumption view and excludes rejected/deleted rows. Four live
  observations are currently rejected by V10 (contradictory levels, mixed
  target units with formatted percentage annotations, or update/profit wording);
  their original rows remain preserved and excluded from the active view. The
  unresolved `#MAGA`/`#MAGMA` live text conflict remains preserved with warning
  `unresolved_symbol_conflict` and is excluded from `unique_live_signals` and
  live deduplication; it is not an eligible signal.
- Exchange is extracted from explicit textual mentions (which may include
  promotional footers) and is not independently verified as the venue where a
  trade executed. Signals with no stated quote/market keep NULL/UNKNOWN
  instrument parts instead of guessing and carry `missing_quote_currency`,
  `missing_asset_class` or `missing_market_type` warnings; 2,729 history signals
  still lack quote currency and 107,340 lack explicit market type (11 live
  eligible accepted rows lack quote currency). The configured Binance benchmark
  stays separate from the original `exchange`.
- 843 history signals have `archive_edit_conflict`: their archive snapshot
  recorded an edit timestamp while the existing history row had NULL; their
  availability is conservatively clamped to the retained archive edit time.
  History text conflicts (69 rows, 37 signals) were reviewed and all are
  markup/format-only differences. Of the live text conflict rows, one is
  markup-only and one is the unresolved symbol conflict excluded above; existing
  evidence was preserved.
- The 2 pre-consolidation live signals that fell before the monitoring boundary
  were moved to history and re-extracted; their raw live messages remain in
  `archive_migration_moved_live` and the pre-migration rows remain in the
  verified backup.
- Parser validation is intentionally strict: conditional instructions,
  contradictory levels, missing entries and mixed target units are rejected,
  which lowers acceptance on ambiguous channel formats. The final independent
  validation reviewed 150 previously unaudited messages (80 accepted, 30
  INCOMPLETE, 30 NON_SIGNAL, 10 empty): 73/80 accepted rows were fully correct
  across instrument, direction, entry, stop, targets, target units and entry
  type (77/80 on core trade fields; 872/880 field checks = 99.1%), and 6 valid
  complete signals were missed. Residual examples include a missing second entry
  value, a dollar-prefixed range classified as STAGED instead of ZONE, omitted
  price-scale notes, missed explicit market/exchange metadata, unsupported entry
  labels/conditional entries and a promo-footer rejection. Accuracy is measured
  only on the reviewed samples, not proven for every stored row.
- Parser baseline v8 and v9 outputs for 5,000 stratified archive samples are
  saved at `logs/parser_baseline_v8.json` and `logs/parser_baseline_v9.json`
  for regression comparison.
- Legacy tables and the `history_archive` schema are intentionally untouched;
  they are not an operational collection path.
