<div align="center">

# Signal Collector

**Trading signal ingestion, extraction, and monitoring infrastructure**

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Database-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Telethon](https://img.shields.io/badge/Telethon-MTProto-26A5E4?logo=telegram&logoColor=white)](https://github.com/LonamiWebs/Telethon)
[![License](https://img.shields.io/badge/License-MIT-64748B)](LICENSE)

**English** · [فارسی](README.fa.md) · [Project Status](docs/STATUS.md) · [Parser Documentation](docs/PARSER.md)

</div>

## Overview

**Signal Collector** is the data foundation of an independent trading signal analytics platform. It collects messages from Telegram channels, extracts structured trading signals, and preserves the underlying evidence in PostgreSQL.

The long-term goal goes beyond signal aggregation: to evaluate signal providers transparently against observed market prices, rather than relying solely on self-reported trading results.

The current implementation covers historical message collection, real-time Telegram ingestion, and signal extraction. Live market data integration and signal outcome tracking are the next stages of development.

## Current Capabilities

| Feature | Description |
| :--- | :--- |
| Historical collection | Retrieve accessible channel history with resumable checkpoints. |
| Real-time ingestion | Capture new messages and observed edit and deletion events. |
| Recovery after disconnection | Combine Telethon's native update recovery with history reconciliation. |
| Signal extraction | Parse multilingual messages into instruments, trade directions, entries, targets, and stop-loss levels using deterministic rules. |
| Data quality validation | Identify incomplete, ambiguous, and non-signal messages, with explicit rejection reasons. |
| Deduplication | Distinguish exact duplicates from near similarities without automatically merging independent trading opportunities. |
| Versioned extraction | Reprocess stored raw messages while preserving original live observations. |
| Auditable persistence | Maintain separate historical and live datasets, message events, and audit records in PostgreSQL. |

## Architecture

```mermaid
flowchart TD
    TG["Telegram / MTProto"] --> H["History Collector"]
    TG --> L["Live Collector"]

    H --> RAW["Raw Messages & Events"]
    L --> RAW
    RAW --> P["Rule-based Signal Parser"]
    P --> D["Validation & Deduplication"]
    D --> PG[("PostgreSQL")]

    M["Market Data Feed"] -.-> T["Live Signal Tracker"]
    PG -.-> T
    T -.-> A["Performance Analytics"]

    classDef implemented fill:#173b38,stroke:#39b6a4,color:#ffffff
    classDef planned fill:#272d3b,stroke:#8993a5,color:#ffffff,stroke-dasharray:5 4

    class TG,H,L,RAW,P,D,PG implemented
    class M,T,A planned
```

Solid connections represent implemented components; dashed connections indicate planned development.

The current architecture uses a single Python application, a command-line interface, and PostgreSQL. It does not require Docker, a separate message broker, or a distributed processing stack.

## Dataset Snapshot

A recorded snapshot of the development database:

| Metric | Count |
| :--- | ---: |
| Historical messages stored | 996,741 |
| Accepted historical signals | 438,008 |
| Historical signals after exact deduplication | 351,571 |
| Live messages stored | 1,539 |
| Recorded live events | 195 |
| Registered sources | 38 |

These figures represent a development database snapshot, not live counters or verified trading performance. See [Project Status](docs/STATUS.md) for detailed metrics, validation results, and known limitations.

## Signal Extraction

The parser is **deterministic and rule-based**, with no dependency on an external language model for signal extraction. Incomplete or ambiguous input is not automatically converted into a valid trading signal.

An illustrative example:

```text
BTC/USDT — LONG
Entry: 95000 - 95200
TP1: 96000
TP2: 97000
SL: 94500
```

| Extracted field | Value |
| :--- | :--- |
| Instrument | BTC/USDT |
| Direction | LONG |
| Entry | 95000–95200 (ZONE) |
| Targets | 96000, 97000 |
| Stop loss | 94500 |

Instrument identity, market type, and exchange are extracted when supported by explicit evidence. Unknown metadata remains unspecified and is flagged rather than presented as confirmed information.

The example demonstrates the extraction structure only; it is not a real trading signal or recommendation. See [Parser Documentation](docs/PARSER.md) for supported formats, acceptance rules, and warning categories.

## Data Model

| Layer | Tables / Views | Purpose |
| :--- | :--- | :--- |
| Raw messages | `history_messages` / `live_messages` | Preserve original message content. |
| Events | `live_events` | Record observed edits and deletions. |
| Signals | `history_signals` / `live_signals` | Store extracted signals and versioned interpretations. |
| Analytical views | `unique_history_signals` / `unique_live_signals` | Expose eligible signals after exact deduplication. |
| State and audit | `history_sync_state` / `recovery_state` / `history_differences` | Support resumable collection, reconciliation, and discrepancy tracking. |

A fixed per-source `live_started_at` boundary separates historical records from live observations. Historical messages must not be presented as newly observed live signals, and re-extraction must not overwrite original live evidence.

## Getting Started

### Prerequisites

- Python 3.12 or later
- [uv](https://docs.astral.sh/uv/)
- PostgreSQL
- Telegram API credentials from [my.telegram.org](https://my.telegram.org)

### Installation

```bash
git clone https://github.com/LeylaKhojasteh/signal-collector.git
cd signal-collector
uv sync
```

Copy `.env.example` to `.env` and configure the Telegram credentials, network connection, and database settings for your environment. The active source list is maintained in [channels.md](channels.md).

For first-time setup, authenticate Telegram locally. Run the database initialization command only when a new project database needs to be provisioned.

```bash
uv run python -m src.cli login
uv run python -m src.cli db-init
uv run python -m src.cli check
```

### Common Commands

| Command | Purpose |
| :--- | :--- |
| `uv run python -m src.cli collect-history --full` | Retrieve accessible source history. |
| `uv run python -m src.cli listen --duration 7200` | Run live ingestion for two hours. |
| `uv run python -m src.cli extract-signals --kind all --dry-run` | Preview extraction results without applying changes. |
| `uv run python -m src.cli extract-signals --kind all` | Extract structured trading signals. |
| `uv run python -m src.cli dedupe-signals --kind all --dry-run` | Preview duplicate detection. |
| `uv run python -m src.cli db-stats` | Inspect database statistics. |
| `uv run python -m pytest -q` | Run the automated test suite. |

## Project Structure

```text
signal-collector/
├── src/
│   ├── collectors/       # Telegram history & live collection
│   ├── database/         # Persistence, schema & migrations
│   ├── extraction/       # Parser, normalization & deduplication
│   ├── cli.py            # Command-line interface
│   ├── config.py         # Application settings
│   └── sources.py        # Source management
├── tests/                # Unit & integration tests
├── docs/                 # Technical documentation
├── channels.md           # Active source registry
├── .env.example          # Environment template
├── pyproject.toml
└── uv.lock
```

## Roadmap

- [x] Historical Telegram message collection
- [x] Real-time ingestion and message change tracking
- [x] Signal extraction, validation, and deduplication
- [ ] Live market trade and candlestick streams
- [ ] Real-time tracking of signal entries, targets, and stop-loss levels
- [ ] Performance measurement and comparison of signal providers
- [ ] Platform dashboard and API
- [ ] Non-Telegram signal sources, subject to access and data quality evaluation
- [ ] Advanced indicator-based analytics and historical backtesting

Real-time monitoring is the current development priority. Historical backtesting is planned as a complementary feature rather than a prerequisite for the core platform.

## Security and Limitations

- Never commit credentials, Telegram session files, or local logs to Git.
- Respect API rate limits and FloodWait responses. Do not share a single Telegram session file between concurrent processes.
- Messages deleted before observation and unrecorded historical edits may not be recoverable.
- Unrecognized message formats may be rejected by the rule-based parser. Acceptance of a signal does not validate its trading claims or profitability.
- Database migrations, including `migrate-archive --apply`, should be executed only after creating a backup and reviewing the dry-run results.
- Data collection and redistribution must comply with applicable source terms and licensing requirements.

Signal Collector is a data collection and analytics project. It does not execute trades, connect to customers' trading accounts, or provide financial advice.

## Documentation

- [Project Status](docs/STATUS.md) — Implementation status, dataset statistics, and validation results.
- [Signal Parser](docs/PARSER.md) — Extraction rules and supported signal formats.
- [Market Benchmark Policy](docs/binance-benchmark-policy.md) — Reference pricing policy for market data.
- [Persian README](README.fa.md) — Persian-language project documentation.

## License

The project source code is released under the [MIT License](LICENSE). This license does not grant rights to use or redistribute third-party source data.
