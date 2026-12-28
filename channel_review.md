# Channel review status

Notes from the channel-by-channel review (2026-12-27 and 2026-12-28).
The parser checks below use `parse_signal()` from `src/extraction/parser.py`
on read-only Telegram samples (the first pass used up to 300 recent messages
per channel).

## Summary (2026-12-28)

- Joined and muted: 33 channels (17 from 27 December morning and 16 active
  from the evening join run).
- Reviewed before the 26 new joins: 18 active channels; 17 remain joined and
  confirmed (some with small notes), after `viachart_app` was removed.
- Removed/rejected: `crypto_proof_1` (mostly forwarded), `Cryptogrowth07`
  (badly formatted; may get a custom parser later), `suncrypto_trading_alerts`
  (dual INR/USD prices), `dongangfreesignals` (copies MYC signals),
  `cfday123` (low volume: about 1.6 signals/week), `algotahlil` (owner chose
  removal after follow-up review), `learn2tradectypto` (low volume:
  about 1.5 signals/week, sell-only), `climaxpy` (source price-scale typos
  were not caught by parser warnings), `CryptoSignalsCCK`, `whale_tank_crypto`,
  `freesignalscryptotrade`, `s101t` (all four rejected after review). All last
  ten were removed at owner request on 2026-12-28. `viachart_app` was removed
  later on 2026-12-28 after the open caveat check (low volume and
  conditional-close format issues).
- Newly joined 26 reviewed on 2026-12-28: after follow-up review and owner
  decisions, 10 were removed at owner request, leaving 16 confirmed (some with
  small parser or overlap notes). The 2 that needed parser work (`btc_tat`,
  `topsignal0_100`) were fixed later on 2026-12-28.
- The two open caveats were checked on 2026-12-28: `QualitySignalsChannel` is
  confirmed (official CQS feed, with heavy exchange-copy duplication), and
  `viachart_app` was removed at the owner's request because of very low volume
  and a conditional-close format that the parser does not handle reliably. It
  was removed from Telegram, its stored rows were deleted, and 33 channels
  remain joined and muted.
- History was collected for all 34 channels that were active at the time. The
  latest live monitoring run on 2026-12-28 covered all 34 sources joined then
  with parser version 7.

## Reviewed channels

| # | Channel | Status | Notes |
|---|---|---|---|
| 1 | `@bananaleaks` | confirmed | clean in sample |
| 2 | `@crypto_futures_scalp` | confirmed | 6 forwarded signals were later purged from DB |
| 3 | `@CryptoBigStar_Signal` | confirmed | direction sometimes inferred from SL/TP levels (`side_inferred_from_levels`) |
| 4 | `@Frsyc` | confirmed | clean in sample |
| 5 | `@FT_Futures_free` | confirmed | clean in sample |
| 6 | `@SpoilerSIGNALS` | confirmed | clean in sample; few messages |
| 7 | `@wazirxp` | confirmed channel, needs parser | 7 of 8 detected signals parsed; `Entry Now` without price, `POWER` symbol, result false positive; moved to future optional parsers |
| 8 | `@Cryptoghost00001` | confirmed | clean in sample |
| 9 | `@mttclub` | confirmed | clean in sample |
| 10 | `@binance_360` | confirmed | forwarded VIP posts are skipped automatically |
| 11 | `@AlphaTradeZonex` | confirmed | many off-topic posts, signal posts clean |
| 12 | `@QualitySignalsChannel` | confirmed (dedupe note) | official Crypto Quality Signals (CQS) free feed; 1,000 posts over 88 days are only 95 distinct setups (about ten exchange copies each); see check below |
| 13 | `@crypto_musk1` | confirmed | forwarded VIP posts are skipped automatically |
| 14 | `MegaLodon Futures` (`1669847400`) | confirmed | 27 of 28 clean `Entry/SL/Tp` parsed; `#POWER` symbol needs a small parser fix; no public username |
| 15 | `@giottusalerts` | confirmed | clean in sample |
| 16 | `@viachart_app` | removed | only 8 signals in 81 days; close-based stops are kept in `stop_note`, but note lines leak into targets and two signals are missed; removed at owner request on 2026-12-28 and stored rows deleted; see check below |
| 17 | `@HIRN_CRYPTO` | confirmed | clean in sample |
| 18 | `@black_whales_vip` | confirmed | clean in sample |
| - | `@crypto_proof_1` | removed | mostly forwarded; left channel and deleted from sources and docs |
| - | `@Cryptogrowth07` | removed | needs a custom parser later; left channel and removed from sources and docs |

## Joined on 2026-12-27 evening, reviewed on 2026-12-28 (26)

Review order follows join order.

| # | Channel | Status | Sample / result |
|---|---|---|---|
| 1 | `@CryptoSignalsCCK` | removed | 38 messages in 14 days, 4 forwarded, 34 original. 1 complete parsed signal (`PEPE LONG`, market entry, TP 0.004137, SL 0.0036878; parsed correctly). 23 other messages are BTC analysis/updates, result posts, premium promos, mostly chart captions. Forwarded VIP posts (3 of them full setups) are skipped automatically. Free channel rarely posts machine-readable signals. |
| 2 | `@whale_tank_crypto` | removed | 300 messages, **210 forwarded (70%)** (user testimonials, VIP posts, channel reposts); 90 original. Only 3 complete signals in original posts (BTC setups), 1 of them mis-parsed symbol `10K` from the risk example instead of BTC. Most original posts are news, results and VIP promos. |
| 3 | `@binancekillersfreesignals` | confirmed | 108 messages, 0 forwarded. 11 complete free signals, all parsed cleanly (symbol, side, entry zone, SL, up to 9 TPs, leverage) with confidence 1.0 and no warnings. Rest are result updates, teasers and VIP upgrade ads; none mis-parsed as signals. |
| 4 | `@myc_crypto_signals` | confirmed (parser fixed 2026-12-28) | 175 messages, 75 forwarded (results/news from associated channel), 100 original. 21 original signals detected; most parse correctly. Gaps: `SET TP1 ... SET TP2 ... SET TP3 ...` format loses TP2/TP3 (4+ cases), `2nd ENTRY` levels sometimes dropped, and one signal `Entry NOW` parses as MARKET. Real free signals exist, but multi-target/multi-entry format needs parser work. |
| 5 | `@crypto_trading_club` | confirmed (minor parser note) | 16 messages in 14 days, 0 forwarded, 7 signals, all main fields parsed (LTC, INJ, APT, TAO, XTZ, ZEC). One ZEC signal lost TP2/TP3, parser kept only TP1 from a `TP1 ... TP2 ... TP3` line. Results and explanations correctly ignored. Very low volume. |
| 6 | `@freesignalscryptotrade` | removed | 15 messages, 2 forwarded (one a full WOO signal from another channel), 13 original. Only 1 original signal (`O/USDT`) in 14 days; direction inferred from levels. Rest are VIP discount ads, payment address, random comments and news. Too little free signal content. |
| 7 | `@farhadlotfizad` | confirmed | 300 messages, 0 forwarded. 61 complete signals, all parsed cleanly with entry, 3 TPs and SL (confidence 1.0). Other posts are Persian result updates, market news, ANAKO promos and personal off-topic chat; none mis-parsed. |
| 8 | `@cfday123` | removed | 239 messages, 62 forwarded (26%, results from associated channel), 177 original with 118 empty photo posts. Only 4 complete original signals in 14 days, all parsed cleanly (entry zone, 5 TPs, SL). Two incomplete drafts had the full signal posted again minutes later. Rest are captions and chatter. |
| 9 | `@algotahlil` | removed | 197 messages, 0 forwarded. 23 template signals parsed (19 are MARKET entry, so no entry price in text); other posts are Persian crypto/gold analysis and news. Gaps: `PEPE` with comma decimals (0.000,003,8) mis-parsed to confidence 0.45; one SOL short level-order warning. Mostly clean. |
| 10 | `@btc_tat` | confirmed (parser fixed 2026-12-28) | 46 messages, 9 forwarded (user thank-you comments), 37 original. 7 complete free signals (`#EVAA`, `#ICNT`, `#BTC`, `#CLO`, `#NOT`, `#POWER`, `#CTR`) use an unlabeled emoji format with two entries and `Tp.` / `STOP`, plus Ourbit referral links. Parser now handles this format, grouped-dot BTC prices (`46.683.1`, `41.000.00`), `#POWER`, and side inference/`سل` shorthand. |
| 11 | `@topsignal0_100` | confirmed (parser fixed 2026-12-28) | 57 messages, 4 forwarded (associated channel), 53 original. 12 parsed signals after fixes, including lowercase `Eden long`. Parser now keeps numbered entry lists, prefers the earlier target label over later `حد سود`/`take profit` mentions, ignores Persian `درصد` allocations, and drops fake `3`/`4` targets. |
| 12 | `@zarrincrypto` | confirmed (dedupe note) | 29 messages, 6 forwarded (same-brand reposts), 23 original. 10 signals parsed with entry/TP/SL correctly, but each setup is posted twice in the same minute (BUY spot and LONG futures versions with slightly different numbers) so there are about 5 distinct setups. Result posts correctly ignored. Duplicate marking (2026-12-28) finds 3 spot/futures pairs (COTI, BTC, ALGO), leaving 7 unique from 10 stored signals. |
| 13 | `@tochka_vkhoda9` | confirmed (parser note) | 86 messages, 0 forwarded. 14 signals parsed correctly (entry, 2 TPs, SL, leverage). One real signal (`1INCH LONG`) was missed because the symbol starts with a digit. Rest are BingX referral promos and result posts. |
| 14 | `@learn2tradectypto` | removed | 22 messages, 0 forwarded. 3 free signals (`ADA SELL` x2, `DOGE SELL`), all parsed cleanly (entry, SL, TP1, TP2). Other posts are market news and a 14-day trial promo, none mis-parsed as signals. |
| 15 | `@temky9` | confirmed | 74 messages, 0 forwarded. 22 Russian-template signals, all parsed correctly with MARKET entry, 3 TPs and SL; warnings only `market_entry_without_reference_price` as expected. No entry price exists in the source. Rest are BingX promos/results. |
| 16 | `@mrktradingchannel` | confirmed (minor parser note) | 48 messages, 4 forwarded (including one full SOL signal from the main channel), 44 original. 4 clean template signals parsed correctly (ETH, BTC, OP, ADA). One narrative signal (ETH entry 1,565.21 / SL 1,613.73 / TP 1,322.50) was missed because the symbol appears in running text and numbers use `$`. Rest are trade updates and narrative analysis. |
| 17 | `@dongangfreesignals` | removed | 43 messages, 0 forwarded. Only 2 complete signals parsed in 14 days plus 1 real signal missed because Telegram escaped its punctuation (`\#`, `\.`). Copy check: its HYPEUSDT 3h signal (16 Dec 10:06) is word-for-word and number-for-number identical to a MYC signal posted 42 minutes earlier (MYC was first). Removed at owner request on 2026-12-28. Left channel and verified not a participant; no DB rows existed. |
| 18 | `@s101t` | removed | 300 messages, 0 forwarded, 86 signals detected, but it is an aggregator that reposts signals from named sources (`Crypto Alliance`, `KostyaKogan`, `CRYPTOLAB`, `Бобровский трейдит`, `BULLISH LIQUIDITY`, `Leader Trade`) with exchange referral boilerplate. Parser also mis-reads several templates: `ПОКУПКА: SHORT` parsed as LONG, comma decimals turned into garbage entry levels, USD targets with `$` dropped. Not an original source and not safe to count. |
| 19 | `@free_crypto_trading_signal_vip` | confirmed (parser fixed 2026-12-28) | 20 messages, 0 forwarded, 18 signals detected. Real free signals are frequent, but parser errors: `SCALP TRADE - ETH` / `HYPE` got symbol `TRADE` or `TYPE` instead of ETH/HYPE; second entry in `Entry : 1) ... 2) ...` dropped (XTZ, BAND, LTC, SKL, ATOM); `$AR BUYING SETUP` and `LONG ... INIT ... Enter B/W` missed. Some messages are labelled `#Vip Signal` and share boilerplate, publish time is as posted in this channel. |
| 20 | `@suncrypto_trading_alerts` | removed | 34 messages, 0 forwarded, 19 signals detected. Format gives both INR and USD prices and parser mixes them. Removed at owner request on 2026-12-28 because the unit differs. Left channel and verified not a participant; no DB rows existed. |
| 21 | `@kenzotradingcommunity` | confirmed | 300 messages, 0 forwarded, 84 signals all parsed cleanly (confidence 1.0, no warnings): entry zone, 4 to 5 targets, stop. Other posts are target-hit/stop-move updates, cancellations, liquidity maps and analysis, none mis-parsed as signals. High signal volume. |
| 22 | `@climaxpy` | removed | 160 messages, 2 forwarded, 158 original. 19 signals parsed (15 exact, 4 MARKET entry warnings); rest are entry/TP updates and analysis. Source anomalies: `ENA` entry 1144-1205 and `STRK` entry 4070-4490 look like wrong price scale in the post itself. The STRK signal (same text and numbers) also appears in `free_crypto_trading_signal_vip` about 9.5 hours later, so both channels probably share an upstream source and double-count that setup. |
| 23 | `@whalescircle` | confirmed (overlap note) | 159 messages, 68 forwarded (43%, premium result reposts), 91 original. 18 free signals parsed cleanly (confidence 1.0): entry zone, 3 targets, SL, leverage. Other posts are result updates and analysis. Overlap note: shares the same signal template and identical setups with `myc_crypto_signals` (e.g. ENSO on 21 Dec, posted 4 minutes apart). |
| 24 | `@best_siignal` | confirmed | 70 messages, 0 forwarded. 9 signals parsed cleanly (confidence 1.0): two entries, 8 targets, SL. Other posts are TP-hit updates, Persian VIP promotions and Ourbit referral ads; none mis-parsed as signals. Low volume (9 signals in 14 days). |
| 25 | `@radcryptosignal` | confirmed | 300 messages, 1 forwarded, 299 original. 15 signals parsed cleanly (confidence 1.0); conditional SL note `(break down 4h)` is preserved in `stop_note`, and the martingale second entry is not mixed into primary entries. The rest (most of the sample) are 4H analyses and news, none mis-parsed as signals. |
| 26 | `@caspian_futures` | confirmed (parser note) | Only 10 messages in 14 days, 0 forwarded. 6 signals parsed cleanly (entry zone, 4 to 5 targets, SL); one real signal (`1000CAT SHORT`) was missed because the symbol starts with digits. Rest are TP-hit result posts. Very clean, very low volume. |

## Review notes

- Forwarded messages are excluded automatically in history, live, edit and
  recovery collection. Forwards in samples are reported for channel quality
  only.
- A channel is "clean" when most original signals parse correctly with the
  shared parser; "needs parser" when real signals exist but the format is not
  covered; "reject" when the channel is mostly forwards, ads, reposts or
  non-extractable commentary.

## Follow-up re-review (2026-12-28, 60-day read-only samples)

Read-only Telegram samples of up to 2,000 messages from the last 60 days were
parsed with the current `parse_signal()`. No parser code or database rows were
changed in this review. Channel removals decided afterwards are recorded in the
Recommendation column and were executed separately: left channel, verified not
a participant, and no DB rows existed.

| Channel | 60-day finding | Recommendation |
|---|---|---|
| `@cfday123` | 1,035 messages, 337 forwarded (33%), 698 original. Only 231 original messages carry text (64 text-only, 167 captions); 467 are media-only (121 photo, 346 other/sticker-like). 14 complete original signals in 9 weeks: 1 to 3 per week, average about 1.6/week. All main fields parsed; one source warning (`AT` short TP1 equals entry 0.1200). | Removed at owner request on 2026-12-28 (low volume). Left channel and verified not a participant; no DB rows existed. |
| `@algotahlil` | 647 messages, 0 forwarded, 83 parsed signals (roughly 9 to 12 per week). 14 limit-entry exact; 62 market-entry with no price in source; 4 missed targets (`Target 0.0238` without a colon: KAVA, BICO, DYDX, SUSHI); 1 comma-decimal PEPE misparse (`0.000,003,8`); 3 source order warnings (SOL short SL below entry, ARB short levels reversed, PEPE). Extra: ETH post 4449 is SHORT market with target 2182 above SL 1635.56 and is not flagged (confidence 0.9). About 75 of 83 clean. | Removed at owner request on 2026-12-28. Left channel and verified not a participant; no DB rows existed. Parser fixes (Target without colon, comma decimals, market-entry target-vs-stop check) remain relevant for other channels. |
| `@zarrincrypto` | Full available history is 29 messages since 20 Dec (6 forwarded, 23 original). 10 parsed signal posts = 7 distinct setups: BTC, COTI and ALGO each posted twice (spot BUY and futures LONG minutes apart with slightly different numbers); WLD and APT once; XLM twice as separate SHORT (21 Dec) and LONG (24 Dec) setups. 5 result posts (2 COTI TP hit, XLM TP hit, ALGO SL hit spot and futures) plus a guide all return INCOMPLETE (missing stop_loss), not SIGNAL. The two result examples supplied in chat were verified: both INCOMPLETE. | Kept at owner request on 2026-12-28. Result posts currently parse as INCOMPLETE; a result-post keyword guard remains future work. Spot/futures duplicates are now marked by duplicate marking (7 unique from 10 stored signals). |
| `@tochka_vkhoda9` | 392 messages, 0 forwarded, 68 signals (6 to 11 per week). 67 exact with entry, 2 TPs, SL and leverage; only BOME is market entry with no price in the source. No missed signals found; promos and results ignored. | Keep, confirmed clean. |
| `@learn2tradectypto` | 93 messages, 0 forwarded, 13 signals (1 to 3 per week, average about 1.5/week), all SHORT/SELL (ADA, DOGE, LINK, SOL, LTC, AVAX), all exact with 1 entry, 2 TPs and SL. Rest is news and 14-day trial promo. | Removed at owner request on 2026-12-28 (low volume, sell-only). Left channel and verified not a participant; no DB rows existed. |
| `@mrktradingchannel` | 183 messages, 6 forwarded, 177 original, 25 parsed signals (about 3/week). Standard template is exact. Problems: BTC update 1512 parsed the old long entry 75,982.9 instead of the new setup entry 78,577.4; ETH dual-scenario post 1543 parsed side LONG with SHORT numbers (1856 / 1976 / 1493, confidence 0.45); 1604 has no numeric target in the source; narrative ETH short 1647 was missed; SILVER (XAG)/USDT and EUR/CAD are real signals in other markets and were missed by the parser (all markets count: crypto, forex, metals, commodities). | Keep with parser coverage for all markets and a guard for update/narrative posts; do not parse update posts blindly. |
| `@whalescircle` | 619 messages, 280 forwarded (45%), 339 original, 72 signals (about 8/week). 66 confidence 1 clean; 4 source SL typos flagged by warnings (MON 0.064 vs entry 0.00715; POWER 0.0111 vs 0.0995; ROBO 0.034 vs 0.00375; SKR 0.00104 vs 0.0096); DUSK entry typo 0.0102 vs 0.098; 1 market-entry BTC. 60-day comparison with MYC: 8 identical setups (ENSO, INIT, BR, G, MORPHO, BLUAI, OPG, LISTA); whalescircle posted first in all 8, 4 to 72 minutes earlier. | Kept. Warnings already flag the source typos. Duplicate marking now marks these 8 MYC copies against the earlier WhalesCircle posts; WhalesCircle rows stay canonical. |
| `@radcryptosignal` | 1,375 messages, 11 forwarded, 1,364 original, 31 parsed signal posts (about 3 to 8 per week). 26 exact with entry, multiple targets, SL and 4H condition in stop_note; 4 market entries (no price in post); 1 false positive: 13 Nov ETH trade update 41212 parsed as entry 1970, SL 4, target 30% (from profit text and 4H candle-close sentence), confidence 0.9; real WOO spot signal 41063 missed; SUI update 42078 with new average entry missed. Standard 4H signal template parses well, but update/analysis posts are unsafe without a guard. | Worth keeping only with a guard that skips update/average-entry/analysis posts (phrases such as update, new entry after average, analysis). Kept; update-post handling still needs care (see parser update below). |
| `@climaxpy` | 464 messages, 3 forwarded, 91 signals (about 10/week): 84 exact, 4 market entry, 3 side inferred from levels (spot posts without LONG/SHORT word). Source price-scale typos: ENA 1144 to 1205 vs later average entry 0.12050; STRK 4070 to 4490 vs average entries 0.04280 and 0.04490; WLFI 4490 to 4720 (likely 0.0449 to 0.0472). Parser stores the raw numbers posted. | Removed at owner request on 2026-12-28 because scale typos passed without parser warnings. Left channel and verified not a participant; no DB rows existed. |

## Parser update (2026-12-28)

Baseline: saved `parse_signal()` output for all 36 saved sample files (8,856 messages, including forwarded rows) before changing code. After each change, every saved sample was re-parsed and compared line by line with the baseline.

Changes made (all conditional on their own marker or format):

- `SET TP1/TP2/TP3`: all targets are kept; previously `SET TP2 0.4000` lost the leading zero and target.
- `2nd ENTRY`: appended as a staged entry alongside the primary entry.
- Multiline numbered entry blocks (`Entry:\n1) ...\n2) ...`): all entries are kept and marked STAGED.
- `SCALP TRADE - ETH/HYPE`: the coin after the dash is used instead of `TRADE`/`TYPE`.
- `BUYING SETUP` + `Entry: CMP till X`: direction LONG and limit entries from the cap price.
- `Enter B/W`: entry label is recognized (the one remaining INCOMPLETE sample lacks any coin symbol in its text).
- Update/management posts are rejected only when they would otherwise parse as complete signals: English `Trade Update`, Persian trade-update/average-entry phrases, and multi-scenario posts with two Entry and two Stop Loss blocks.
- All markets: parenthesized alias pairs such as `SILVER (XAG)/USDT` use the ticker `XAG`; uppercase fiat pairs such as `EUR /CAD` are accepted when followed by a side/setup word.
- Digit-leading symbols such as `1INCH`, `1000CAT`, `1000PEPE` are accepted; timeframe tokens like `4H` are excluded.
- Persian staged entries (`ورود اول/دوم/سوم`, `پله اول/دوم`) and numbers attached to Persian words (`زیر0.009`) are recognized. Two prior radcrypto entries whose zone touches the stop now carry order warnings instead of confidence 1.0.

Regression result: 62 of 8,856 sample messages changed output (including duplicate 14-day/60-day copies): 10 newly parsed complete signals, 5 update posts removed from signals, 39 existing signals gained entries or targets or fixed symbol, and 8 INCOMPLETE reasons improved. No previously correct signal lost fields or changed side/symbol incorrectly. Two radcrypto spot setups (`AVAX`, `FIL`) now correctly include zones that touch the stop, so their confidence dropped with `stop_not_below_long_entry`.

Automated tests: 79 passed (`pytest -q`), including new tests for every format above and update guards.

### Second parser pass: `btc_tat` and `topsignal0_100` (2026-12-28)

Baseline saved again before this pass (36 files, 8,856 rows). Changes:

- `btc_tat` emoji-bullet template with standalone `Tp.` and `STOP` lines: takes both emoji-prefixed entries, all bullet targets, and the stop from the `STOP` line; `#POWER` is accepted in this exact format. Grouped-dot BTC levels (`46.683.1`, `41.000.00`, `36.000.00`) are read only when they match the unambiguous digit-grouping pattern. `سل` on its own line means SHORT; missing side is inferred from levels as before.
- Persian numbered entry lists under `نقاط ورود` / `نقطه ورود` keep every numbered price and mark them STAGED.
- Target extraction now chooses the earliest valid target label instead of always preferring a later `حد سود` / `take profit` mention in a disclaimer or management note. This fixed `BTC SHORT` empty targets plus the same issue in MYC and legacy Russian samples.
- Persian `درصد` / `٪` after a number is treated as a percentage, so wallet allocation numbers (`۳ درصد ولت`) no longer become fake final targets.
- A lowercase title line such as `Eden long` is accepted as a symbol only when entry/stop/target labels are also present; plain prose like `esports long` stays unsymbolized.

Regression result for this pass: 24 of 8,856 sample messages changed (7 `btc_tat`, 7 `topsignal0_100`, 2 `long_myc_crypto_signals`, 8 legacy `s101t` target fixes). Combined with the first pass, 86 sample messages differ from the original baseline; no previously correct signal lost fields or changed side/symbol wrongly.

Stored data was re-extracted with parser version 6 without touching Telegram: history has 28,659 messages and 7,775 signals; live signals were refreshed for active messages. The live listener was restarted for all 34 sources and is running with the new parser.

Automated tests: 82 passed (`pytest -q`).

### Full code and parser debug pass (2026-12-28, parser version 7)

A baseline of the 36 sample files (8,856 rows) was saved before debugging. Confirmed parser issues fixed:

- Persian direction words are bounded on Persian/Arabic letters, so words like `فروشنده` / `خریداران` no longer count as SHORT/LONG signals.
- `USD/JPY` and other USD-base fiat pairs keep `USD` as the symbol instead of falling back to the quote currency. Structural words (`LONG`, `SHORT`, `TRADE`, etc.) are rejected even after an explicit pair or tag. Explicit symbol labels no longer match substrings such as `Coinbase` -> `BASE`, and pair matching is not taken from URL slashes/dots.
- `_TARGET_MARKERS_RE` no longer eats the integer part of the price after `TP2 877.43` / `حد سود: Target 0.0238`; this restored hundreds of missing targets in stored history. Target labels still choose the earliest valid label.
- Leading-dot prices (`.3400`) and a sentence-ending period at the end of the complete message are parsed, without allowing arbitrary sentence periods in prose. `_NUMBERED_ENTRY_RE` no longer mistakes `ENTRY 0.3660` for entry index 0, and entry labels can put their value on the next line.
- Persian/Arabic percent signs and `درصد` after a stop are skipped instead of becoming a fake price stop; non-finite floats are ignored; `_segment` no longer truncates a long number into a different finite value.
- `_PERCENT_RE` accepts `٪` as well as `%`.

Regression result vs the debug-start baseline: 185 sample rows changed, all non-signal reason improvements or intended signal improvements; no previously correct signal lost fields or changed side/symbol wrongly. Intended signal changes: 4 existing signals gained missing targets (3 legacy `algotahlil`, 1 `crypto_trading_club`), and 3 MYC signals previously `INCOMPLETE` (missing stop) became complete signals.

Stored data was re-extracted with parser version 7: history now has 28,659 messages and 7,778 signals. Compared with stored version 6 output, 4 missing signals were added, 1 false positive (`TOPSIGNAL0_100` narrative `NOT` post) was removed, and 248 signals were updated, mostly restored targets or removed bogus secondary stops from Persian allocation percentages. Live signals were refreshed for active messages.

Other code fix: reconciliation after reconnect now stores a live signal when an existing live message is edited into a complete signal, matching the live event path (new regression test added).

Automated tests after the duplicate-marking pass: 98 passed (`pytest -q`).

## Open caveat check (2026-12-28)

### `@QualitySignalsChannel` (confirmed)

- The channel is the official Crypto Quality Signals (CQS) free feed: its
  posts say `New FREE signal`, link to `cryptoqualitysignals.com`, and carry
  CQS signal IDs per exchange.
- All 1,000 stored history posts parsed as complete signals with confidence
  1.0 and no warnings. They cover 88 days (30 September to 27 December) and
  only 95 distinct setups, or about 1.1 setups per day (7.5 per week). Each
  setup is posted once per exchange, with 1 to 15 copies over a few minutes
  (average about 10.5 posts per setup; most setups have 10 to 15 copies).
- Comparison with `@cqsfreecornix` (`CQS Free Cornix`): a read-only sample of
  985 messages from 29 October to 28 December had 276 signal IDs, of which 271
  also appear in `QualitySignalsChannel`. Shared posts have the same text and
  numbers, apart from the chart link becoming the word `Chart`, and are
  published within -42 to +48 seconds of each other (Quality first in 164 of
  271). Both are official CQS feeds receiving the same feed, not one copying an
  unrelated channel. Do not add `@cqsfreecornix` as a second source.
- No exact signal-level match (symbol, side, entries, stop and targets within
  24 hours) was found with any other active channel in the database.
- Verdict: keep and confirm. Duplicate marking marks the extra exchange copies
  (905 of 1,000 history rows); the unique history view has 95 setups for this
  channel.

### `@viachart_app` (removed on 2026-12-28)

- Full available history is 48 messages (28 January to 27 December; 35 since
  7 October). Eight posts are real signals: BIO (8 October), TIA (13 October),
  INJ (21 October), GENIUS (17 December), ETH (17 December), PEPE (20 December),
  KAT (22 December) and ROBO (23 December). That is about 0.7 signals per week
  over 81 days. The APT post on 10 October is an analysis template (score,
  entry, SL and TPs, no direction) and is not counted as a clean signal.
- Six signals parse: BIO, TIA, INJ, GENIUS, KAT and ROBO. The original caveat
  about close-based stops is partly handled: the numeric level stays in
  `stop_loss` and the condition is kept in `stop_note` as `4H close below $`
  or `daily close below $`.
- Four of the eight signals have problems in the current parser:
  - `ROBO` (23 December) gets a false third target `0.00262`, which is the
    breakout-confirmation note `💡 Breakout confirmed by a 4H close above
    ~$0.00262`, not a target.
  - `KAT` (22 December) gets a false second target `0.0027`, the same kind of
    breakout-confirmation note.
  - `ETH` (17 December) gets a false second target `1400` from the note
    `💡 Relief rally stays valid above $1,400`. Because that target is below
    the entry zone, side inference fails and the signal is `INCOMPLETE`.
  - `PEPE` (20 December) is `INCOMPLETE` because its entry is conditional
    (`Entry: weekly close above $0.0000047`) and is not parsed as an entry.
- Verdict: removed at the owner's request on 2026-12-28. It failed the volume
  standard used for earlier removals and four of its eight signals were
  misparsed or missed. Left the channel and verified not a participant; deleted
  its stored rows (48 history messages, 6 history signals, 1 live message, 1
  history sync state row, 1 recovery state row and 1 source row) and its
  join-state entries. The parser was not changed.
