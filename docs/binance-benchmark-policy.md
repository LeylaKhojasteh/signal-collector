# Binance benchmark policy

These approved rules define the price benchmark for future market-data and
backtesting work. They do not change stored signals.

- Binance is the benchmark price exchange for CRYPTO signals.
- Binance Futures is the default benchmark market for CRYPTO when no market type
  is explicitly specified.
- Explicit Spot signals use Binance Spot.
- Explicit contract, perpetual or other market specifications are respected.
- Original extracted `exchange` and `market_type` metadata stay unchanged; they
  record what the message states, not the benchmark venue.
- Binance is a comparison benchmark, not the original execution venue.
- Unavailable or incompatible Binance instruments must not be silently
  substituted or converted; they need explicit handling or exclusion.
- Non-crypto instruments (forex, metals, commodities) require separate
  price-data sources and are outside this benchmark.
- Historical signals are not rewritten or re-extracted merely to apply this
  policy. Spot, futures and perpetual markets stay distinct, and `BTC/USD` is
  not converted to `BTC/USDT` or mapped to another asset.

Configuration: `CRYPTO_BENCHMARK_EXCHANGE` defaults to `BINANCE`, and
`Settings.benchmark_exchange_for(asset_class)` returns the configured venue only
for CRYPTO. No exchange-mapping service or database table is used.
