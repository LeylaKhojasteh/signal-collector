# Parser reference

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
