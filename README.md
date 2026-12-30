# signal-collector

**English** | [فارسی](README.fa.md)

CLI tool for collecting Telegram trading channels and extracting signals with a
deterministic rule-based parser into local PostgreSQL. No web panel, API or
trading integration yet.

## How it works

```mermaid
flowchart LR
    TG[Telegram] --> RAW[Raw messages + events]
    RAW --> P[Rule-based parser]
    P --> SIG[Signal tables]
    SIG --> VIEW[unique views]
```

- `channels.md` is the single active source list. Collection uses Telethon via
  a local SOCKS5 proxy; only one process may open the session.
- **HISTORY:** messages published before each channel's fixed
  `live_started_at`.
- **LIVE:** messages from that boundary onward, plus observed edits/deletions
  (`live_events`). Rows recovered from the archive are marked
  `archive_recovered`.

History collection is resumable (`collect-history --full`). `listen` handles
new messages, edits, deletions, catch-up and reconciliation. `extract-signals`
reruns the parser from stored raw messages; live observation rows are never
overwritten (corrected interpretations live in `reparsed_*` columns).
Deduplication marks exact duplicates separately from near-similarity rows, and
near rows stay in the unique views.

## Data layers

| Layer | Objects | Purpose |
|---|---|---|
| Raw | `history_messages`, `live_messages`, `live_events` | Original messages and observed edit/delete events |
| Signal observations | `history_signals`, `live_signals` | What the parser extracted, including rejected/deleted/conflicted evidence |
| Consumption views | `unique_history_signals`, `unique_live_signals` | Eligible, deduplicated signals for analysis and backtesting |

State and audit tables: `history_sync_state`, `recovery_state`,
`history_differences`, and migration audit tables. Legacy `history_archive`
and older tables are kept only for rollback and are not used operationally.

## Quick start

Requires Python 3.12+, `uv` and PostgreSQL. Copy `.env.example` to `.env` and
fill in Telegram credentials, phone, proxy and `DATABASE_URL`. `.env`,
`sessions/` and logs are ignored by Git.

```powershell
uv sync
.venv\Scripts\python.exe -m src.cli login
.venv\Scripts\python.exe -m src.cli db-init
.venv\Scripts\python.exe -m src.cli check
.venv\Scripts\python.exe -m src.cli db-stats
```

Common commands:

```powershell
.venv\Scripts\python.exe -m src.cli collect-history --full
.venv\Scripts\python.exe -m src.cli listen --duration 7200
.venv\Scripts\python.exe -m src.cli extract-signals --kind all --dry-run
.venv\Scripts\python.exe -m src.cli extract-signals --kind all
.venv\Scripts\python.exe -m src.cli dedupe-signals --kind all --dry-run
.venv\Scripts\python.exe -m pytest -q
```

Example `db-stats` output:

```text
Separated data: live=1539 | history=996741 | live events=195 | differences=4
History signals: accepted=438008 | canonical_only=327106 | exact_dedup=351571 | exact_duplicates=86437 | near_similarity_kept=24465
Live signals: original_rows=454 | current_accepted=444 | excluded_unresolved_symbol_conflict=1 | rejected=4 | deleted=5 | canonical_only=397 | exact_dedup=398 | exact_duplicates=46 | near_similarity_kept=1
Database: 38 sources | total size: 3.0 GB
```

`migrate-archive --apply` writes to the real database and needs a backup and
owner approval; `--dry-run` is read-only. The legacy archive is not dropped
automatically.

## Parser in brief

- Deterministic and rule-based; a complete signal needs an instrument,
  direction, entry, numeric stop loss and at least one target.
- Strict: missing entries, conditional or contradictory levels, mixed
  price/percent targets and ambiguous decimals are rejected with reasons.
- Instrument identity (`base_asset`, `quote_asset`, `market_type`,
  `asset_class`, explicit `exchange`) stays separate from the display symbol;
  missing metadata is NULL plus warnings.
- Full format and warning reference: [docs/PARSER.md](docs/PARSER.md).

## Docs

- [docs/STATUS.md](docs/STATUS.md) — current counts, validation metrics, backup status and known limitations
- [docs/PARSER.md](docs/PARSER.md) — parser rules and supported formats
- [docs/binance-benchmark-policy.md](docs/binance-benchmark-policy.md) — benchmark policy for future market data

## Project layout

- `src/cli.py`, `src/config.py`, `src/sources.py`: commands, settings, active sources
- `src/collectors/`: Telegram client, history and live collectors
- `src/database/`: schema/queries, bootstrap, legacy migration
- `src/extraction/`: parser, normalization, versioned pipeline, deduplication
- `tests/`: offline tests and isolated-schema PostgreSQL tests
