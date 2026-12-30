# Current status and known limitations

Last updated: 2026-12-30.

## Current status

- **Stage:** quality-validation audit, full Parser V10 re-extraction, final
  150-message independent parser validation and final database integrity
  verification completed locally on 2026-12-30. Parser version 10. An initial
  stratified 316-message review across all 33 active archived sources was
  followed by 150 previously unreviewed messages (seed 20261231, all 33 sources;
  80 accepted, 30 INCOMPLETE, 30 NON_SIGNAL, 10 empty).
- **Channels:** 33 confirmed active channels in `channels.md`; `sources` has 38
  local source records including inactive/legacy entries.
- **HISTORY:** 996,741 raw messages (including forwarded rows) and 438,008
  accepted Parser V10 signals (SIGNAL=438,008; INCOMPLETE=57,987;
  NON_SIGNAL=405,824; unparsed/forwarded/empty=94,922). V10 accepted 43,861 new
  signals and removed 21 previously accepted signals versus V9; 334,938 accepted
  signals were corrected and 522,999 scanned messages unchanged. All 438,008
  history signals have `parser_version=10`.
- **LIVE:** 1,539 raw messages (408 `archive_recovered`) and 454 `live_signals`
  rows: 453 preserved original rows (`parser_version=8`) plus 1 new Parser V10
  row (`signal_origin='reparsed'`). Parser-accepted interpretations: 445 (444
  original rows + 1 new row); 4 rejected (2 INCOMPLETE, 2 NON_SIGNAL); 5
  deleted/unprocessed; 1 accepted interpretation (`#MAGA` vs archive `#MAGMA`)
  carries `unresolved_symbol_conflict` and is excluded from eligible
  consumption. Eligible accepted: 444 (443 original rows + 1 new row).
  `reparsed_parser_version=10` on 448 rows; 6 rows have no reparsed result (5
  deleted originals + 1 new row).
- **Deduplication (history):** 438,008 accepted; canonical-only
  `duplicate_of IS NULL`=327,106; exact-deduplicated (canonical +
  near-similarity)=351,571; exact duplicates=86,437; near similarities kept in
  unique views=24,465. Cross-channel duplicates=72,310 rows (63,410 exact, 8,900
  near), preserving source rows.
- **Deduplication (live eligible accepted):** 444 accepted; canonical-only=397;
  exact-deduplicated=398; exact duplicates=46; near similarities kept=1.
- **Consumption views:** `unique_live_signals` returns only eligible accepted,
  non-deleted rows (excluding rejected, deleted and `unresolved_symbol_conflict`
  rows), with corrected fields from `reparsed_signal` for re-extracted live
  observations and raw fields for rows parsed directly by the current parser.
  Current view result: 398 rows (397 canonical + 1 near-similarity).
  `unique_history_signals` returns 351,571 rows (327,106 canonical + 24,465
  near).
- **Timestamps:** all 334 original `live_observation` rows with missing
  `signal_available_at` are recovered from existing evidence (311 at
  `received_at`, 19 later at max edit-event recorded time, 4 later due to
  published_at 1s after local receipt); 0 acceptances pre-date publication. The
  843 history signals with archive edited-at conflicts have availability
  clamped to the archive edit time and warning `archive_edit_conflict`. Newly
  corrected live interpretations keep re-extraction availability and are not
  backdated.
- **Instrument identity:** history quote NULL=2,729; asset_class NULL=2,685;
  market_type NULL=107,340; live eligible quote NULL=11, asset_class NULL=10,
  market_type NULL=354; 0 invalid exchange placeholders remain. Missing values
  are explicit NULLs plus eligibility warnings; Binance remains a separate
  benchmark setting only.
- **Backup:** `C:\Users\Lenovo\signal-collector-backups\pre_quality_validation_20261230_195343.dump`
  verified readable (`pg_restore --list` 136 entries, full stream zero stderr;
  SHA-256 stored beside it). Rollback notes are in
  `ROLLBACK_INSTRUCTIONS_quality_validation.txt`. The earlier
  archive-migration backup and legacy schema/tables remain untouched. A
  separate test restore was not performed because the project role lacks
  CREATEDB/superuser and no admin password was available.
- **Live monitoring:** collector untouched; zero Telegram API requests and no
  listener/session started in this stage. The listener is not running.
- **Tests:** 148 passed with `pytest -q`, including isolated-schema PostgreSQL
  integration tests.

## Known limitations

- Live collection sees only what Telegram delivers. A channel may edit a
  message before receipt, and old/deleted content cannot always be restored.
- Deletions during a disconnect are detected only inside the reconciliation
  scan range. Truncated scans stay uncaught-up and are reported as errors.
- `live_signals` keeps original observation evidence unchanged (except filling
  missing original `signal_available_at` from existing evidence). Corrected
  interpretations remain in `reparsed_signal`/`reparsed_status`;
  `unique_live_signals` is the active consumption view and excludes
  rejected/deleted rows. Four live observations are currently rejected by V10
  (contradictory levels, mixed target units with formatted percentage
  annotations, or update/profit wording); their original rows remain preserved
  and excluded from the active view. The unresolved `#MAGA`/`#MAGMA` live text
  conflict remains preserved with warning `unresolved_symbol_conflict` and is
  excluded from `unique_live_signals` and live deduplication; it is not an
  eligible signal.
- Exchange is extracted from explicit textual mentions (which may include
  promotional footers) and is not independently verified as the venue where a
  trade executed. Signals with no stated quote/market keep NULL/UNKNOWN
  instrument parts instead of guessing and carry `missing_quote_currency`,
  `missing_asset_class` or `missing_market_type` warnings; 2,729 history
  signals still lack quote currency and 107,340 lack explicit market type (11
  live eligible accepted rows lack quote currency). The configured Binance
  benchmark stays separate from the original `exchange`.
- 843 history signals have `archive_edit_conflict`: their archive snapshot
  recorded an edit timestamp while the existing history row had NULL; their
  availability is conservatively clamped to the retained archive edit time.
  History text conflicts (69 rows, 37 signals) were reviewed and all are
  markup/format-only differences. Of the live text conflict rows, one is
  markup-only and one is the unresolved symbol conflict excluded above;
  existing evidence was preserved.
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
  price-scale notes, missed explicit market/exchange metadata, unsupported
  entry labels/conditional entries and a promo-footer rejection. Accuracy is
  measured only on the reviewed samples, not proven for every stored row.
- Parser baseline v8 and v9 outputs for 5,000 stratified archive samples are
  saved at `logs/parser_baseline_v8.json` and `logs/parser_baseline_v9.json`
  for regression comparison.
- Legacy tables and the `history_archive` schema are intentionally untouched;
  they are not an operational collection path.
