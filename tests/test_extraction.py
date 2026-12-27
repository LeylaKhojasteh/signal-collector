"""Offline tests for the rule-based signal extractor."""
from src.extraction import parse_signal
from src.extraction.normalize import normalize_text


def test_normalize_persian_digits_and_spacing():
    assert normalize_text("حد ضرر: ۱۲٫۵۰   دلار") == "حد ضرر: 12.50 دلار"
    assert normalize_text("1️⃣ Entry") == "1) Entry"


def test_russian_market_entry_signal():
    text = (
        "🚀Заходим OP long 25Х ▪️ Сделка вне марафона Вход: по рынку "
        "Тейки - 0.06306 0.06404 0.06657 Стоп: 0.05901 "
        "Фиксируем 50% на первой цели"
    )
    result = parse_signal(text)
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.symbol == "OP"
    assert signal.side == "LONG"
    assert signal.entry_type == "MARKET"
    assert signal.entries == ()
    assert signal.entry_note == "по рынку"
    assert signal.stop_loss == 0.05901
    assert [t.value for t in signal.targets] == [0.06306, 0.06404, 0.06657]
    assert signal.leverage == "25x"
    assert "market_entry_without_reference_price" in signal.warnings


def test_english_short_with_tp_and_leverage():
    text = "XTZ/USDT 📉 SELL 🛫Entry zone: 0.1819 💰TP1 0.1363 ✖️SL 0.2201 〽Leverage: 10x"
    result = parse_signal(text)
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.symbol == "XTZ"
    assert signal.side == "SHORT"
    assert signal.entries == (0.1819,)
    assert signal.stop_loss == 0.2201
    assert [t.value for t in signal.targets] == [0.1363]
    assert signal.leverage == "10x"
    assert signal.confidence == 1.0


def test_dual_inr_usd_prices_keep_usd_levels():
    result = parse_signal(
        "NEW TRADE ALERT = ADA Token= ADA/INR OR ADA/USDT Position - SHORT Leverage: 5X "
        "ENTRY ZONE : INR 11.80/ 0.1242 $ Target 1 : INR 11.29/ 0.1188 $ "
        "Target 2 : INR 10.78/ 0.1134 $ Stop Loss : INR 12.80/ 0.1347 $"
    )
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.symbol == "ADA" and signal.side == "SHORT"
    assert signal.entries == (0.1242,)
    assert signal.stop_loss == 0.1347
    assert [t.value for t in signal.targets] == [0.1188, 0.1134]
    assert signal.warnings == ()


def test_single_letter_pair_and_numeric_tag_symbols():
    single = parse_signal(
        "O/USDT #LONG ENTRY :- 1.13 - 1.07 TARGET :- 1 : 1.18 2 : 1.26 3 : 1.35 STOP-LOSS :- 1.01"
    )
    assert single.message_type == "SIGNAL"
    assert single.signal is not None
    assert single.signal.symbol == "O" and single.signal.side == "LONG"
    assert single.signal.entries == (1.13, 1.07)
    assert single.signal.stop_loss == 1.01
    assert [t.value for t in single.signal.targets] == [1.18, 1.26, 1.35]

    numeric = parse_signal("#1000RATS LONG Entry 0.05 SL 0.04 TP 0.06, 0.07")
    assert numeric.message_type == "SIGNAL"
    assert numeric.signal is not None
    assert numeric.signal.symbol == "1000RATS"


def test_market_entry_inferred_only_when_stop_and_targets_exist():
    market = parse_signal(
        "$LINK SHORT LEV 25 SL 7.721 Tp list 1 7.449 2 7.374 3 7.073 @example"
    )
    assert market.message_type == "SIGNAL"
    signal = market.signal
    assert signal is not None
    assert signal.entry_type == "MARKET" and signal.entries == ()
    assert signal.stop_loss == 7.721
    assert [t.value for t in signal.targets] == [7.449, 7.374, 7.073]
    assert "market_entry_without_reference_price" in signal.warnings

    no_targets = parse_signal("BTC LONG SL 60000 only commentary and exits")
    assert no_targets.message_type == "INCOMPLETE" and no_targets.signal is None


def test_numbered_entry_take_profit_and_stop_targets_template():
    result = parse_signal(
        "#ENA/USDT Signal Type: Regular (Long) Leverage: Cross (20x) Margin: 2.0% "
        "Entry Targets: 1) 1144 2) 1205 Take-Profit Targets: 1) 1240 2) 1270 3) 1330 "
        "Stop Targets: 1) 1116 Published by: @example"
    )
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.entries == (1144.0, 1205.0)
    assert signal.stop_loss == 1116.0
    assert [t.value for t in signal.targets] == [1240.0, 1270.0, 1330.0]
    assert signal.warnings == ()
    assert signal.confidence == 1.0


def test_multiline_entry_targets_template():
    result = parse_signal(
        "#ENA/USDT\nSignal Type: Regular (Long)\nLeverage: Cross (20x)\nMargin: 2.0%\n\n"
        "Entry Targets:\n1) 1144\n2) 1205\n\nTake-Profit Targets:\n1) 1240\n2) 1270\n"
        "3) 1330\n\nStop Targets: \n1) 1116\n\nPublished by: @example"
    )
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.entry_type == "STAGED"
    assert signal.entries == (1144.0, 1205.0)
    assert signal.stop_loss == 1116.0
    assert [t.value for t in signal.targets] == [1240.0, 1270.0, 1330.0]
    assert signal.warnings == ()
    assert signal.confidence == 1.0


def test_staged_entries_on_separate_lines_and_zone():
    staged = parse_signal(
        "$SOL LONG\nEntry 1: 180\nEntry 2: 175\nSL: 168\nTP1: 190\nTP2: 200\nTP3: 215\nLeverage: 5x"
    )
    assert staged.signal is not None
    assert staged.signal.symbol == "SOL"
    assert staged.signal.entry_type == "STAGED"
    assert staged.signal.entries == (180.0, 175.0)
    assert [t.value for t in staged.signal.targets] == [190.0, 200.0, 215.0]

    zone = parse_signal(
        "ETH/USDT SHORT\nEntry Zone: 3200 - 3250\nStop Loss: 3350\nTP1: 3100\nTP2: 3000\nTP3: 2850"
    )
    assert zone.signal is not None
    assert zone.signal.side == "SHORT"
    assert zone.signal.entry_type == "ZONE"
    assert zone.signal.entries == (3200.0, 3250.0)
    assert zone.signal.stop_loss == 3350.0
    assert [t.value for t in zone.signal.targets] == [3100.0, 3000.0, 2850.0]


def test_persian_signal_fields():
    text = (
        "سیگنال جدید\nنماد: LINK\nجهت: خرید\nنقطه ورود: 12.50 و 12.20\n"
        "حد ضرر: 11.80\nتارگت: 13.50 - 14.00 - 15.00"
    )
    result = parse_signal(text)
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.symbol == "LINK"
    assert signal.side == "LONG"
    assert set(signal.entries) == {12.5, 12.2}
    assert signal.stop_loss == 11.8
    assert [t.value for t in signal.targets] == [13.5, 14.0, 15.0]
    assert signal.confidence == 1.0


def test_market_commentary_and_result_updates_are_not_signals():
    commentary = (
        "BTC swept the 46k FVG and bounced to 50K. Market still volatile today. "
        "Not financial advice."
    )
    assert parse_signal(commentary).message_type == "NON_SIGNAL"

    update = "TP1 hit on ETH long, move stop to entry"
    assert parse_signal(update).message_type == "NON_SIGNAL"

    empty = parse_signal("   ")
    assert empty.message_type == "NON_SIGNAL"
    assert empty.reasons == ("empty_message",)


def test_pair_symbol_keeps_coin_names_that_are_english_words():
    result = parse_signal(
        "🟢Buy/Long- POWER/USDT (Highly Risk) Scalping Trade (CROSS) Entry Point 0.1167- 0.098 "
        "⚠️ Leverage - 5x to 20x 🎯 Targets ⛳️ Tp 1 👉 0.1180 Tp 2 👉 0.120 Tp 3 👉 0.1259 "
        "🚨 Stop Loss- 👉 0.097 💰 Recommend to trade maximum 3% of total funds."
    )
    assert result.message_type == "SIGNAL"
    assert result.signal is not None
    assert result.signal.symbol == "POWER"
    assert result.signal.side == "LONG"
    assert result.signal.entry_type == "ZONE"
    assert set(result.signal.entries) == {0.1167, 0.098}
    assert result.signal.stop_loss == 0.097
    assert [t.value for t in result.signal.targets][:2] == [0.118, 0.12]


def test_instant_entry_is_market_entry():
    result = parse_signal("$PEPE LONG ALERT Entry : instant ✅ TP: 0.0041370 ++ SL: 0.0036878 (-5.7%)")
    assert result.message_type == "SIGNAL"
    assert result.signal is not None
    assert result.signal.symbol == "PEPE"
    assert result.signal.entry_type == "MARKET"
    assert result.signal.stop_loss == 0.0036878
    assert [t.value for t in result.signal.targets] == [0.004137]


def test_missing_stop_is_incomplete_not_signal():
    result = parse_signal("$PEPE LONG ALERT Entry: 0.00001 TP: 0.000012")
    assert result.message_type == "INCOMPLETE"
    assert result.signal is None
    assert "stop_loss" in result.reasons


def test_multiple_stop_losses_are_both_kept():
    result = parse_signal(
        "#JELLYJELLYUSDT\n\nEntry: 0.0253\n\nTarget 1: 0.0257\nTarget 2: 0.0261\n"
        "Stop loss 1: 0.0243\nStop loss 2: 0.0220"
    )
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.symbol == "JELLYJELLY" and signal.side == "LONG"
    assert signal.stop_loss == 0.0243
    assert signal.extra_stops == (0.0220,)
    assert [t.value for t in signal.targets] == [0.0257, 0.0261]


def test_emoji_bullet_targets_without_label_are_extracted():
    text = (
        "🧑‍💻 SPOILER SIGNALS\n\n⭕️ COIN: NEO-USDT\n↔️ SIGNAL TYPE: Short\n"
        "♻️ Entry Point:\n2.339 - 2.388\n\n🔰 SCALPING 🔰\n"
        "⛳️ 2.295\n⛳️ 2.246\n⛳️ 2.197\n\n☀️ DAY TRADING\n"
        "⛳️ 2.149\n⛳️ 2.101\n⛳️ 2.053\n\n🚭 Stop loss: 2.454"
    )
    result = parse_signal(text)
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.symbol == "NEO" and signal.side == "SHORT"
    assert [t.value for t in signal.targets] == [2.295, 2.246, 2.197, 2.149, 2.101, 2.053]
    assert "missing_numeric_targets" not in signal.warnings


def test_invalid_level_order_is_flagged_not_silently_accepted():
    result = parse_signal("BTC/USDT LONG\nEntry: 100\nSL: 110\nTP1: 90")
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.confidence < 1.0
    assert "stop_not_below_long_entry" in signal.warnings
    assert "target_not_above_long_entry" in signal.warnings
