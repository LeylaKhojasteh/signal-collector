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
    update_result = parse_signal(update)
    assert update_result.message_type == "RESULT"
    assert update_result.signal is None
    assert update_result.result is not None
    assert update_result.result.event == "TP_HIT"
    assert update_result.result.target_number == 1
    assert update_result.result.symbol == "ETH"

    empty = parse_signal("   ")
    assert empty.message_type == "NON_SIGNAL"
    assert empty.reasons == ("empty_message",)


def test_take_profit_result_with_profit_and_duration():
    result = parse_signal(
        "#NEAR/USDT Take-Profit target 1 ✅ Profit: 73.7327% 📈 Period: 18 hr 55 min ⏰"
    )
    assert result.message_type == "RESULT"
    assert result.signal is None
    assert result.result is not None
    assert result.result.symbol == "NEAR"
    assert result.result.event == "TP_HIT"
    assert result.result.target_number == 1
    assert result.result.pnl_percent == 73.7327
    assert result.result.duration_text == "18 hr 55 min"
    assert result.result.confidence == 1.0


def test_stop_loss_result_is_negative_pnl():
    result = parse_signal("#BTC/USDT Stop Target Hit ⛔ Loss: 5.5014% 📉")
    assert result.message_type == "RESULT"
    assert result.result is not None
    assert result.result.symbol == "BTC"
    assert result.result.event == "SL_HIT"
    assert result.result.target_number is None
    assert result.result.pnl_percent == -5.5014

    plain = parse_signal("Stop loss hit ❌ On to the next setup.")
    assert plain.message_type == "RESULT"
    assert plain.result is not None
    assert plain.result.event == "SL_HIT"
    assert plain.result.symbol is None
    assert plain.result.confidence == 0.8


def test_persian_result_messages():
    tp = parse_signal("#APE/USDT تاچ شد تارگت 3 ✅ سود: 36.7589% 📈 در: 3 ساعت 6 دقیقه ⏰")
    assert tp.message_type == "RESULT"
    assert tp.result is not None
    assert tp.result.symbol == "APE"
    assert tp.result.event == "TP_HIT"
    assert tp.result.target_number == 3
    assert tp.result.pnl_percent == 36.7589
    assert tp.result.duration_text == "3 ساعت 6 دقیقه"

    sl = parse_signal("#SUIUSDT 📌 شماره سیگنال #1984 ❌ حد ضرر خورد 💲 قیمت حد ضرر: 0.5964 📉 ضرر (بازده اهرمی سیگنال): -20.44%")
    assert sl.message_type == "RESULT"
    assert sl.result is not None
    assert sl.result.symbol == "SUI"
    assert sl.result.event == "SL_HIT"
    assert sl.result.pnl_percent == -20.44

    all_tp = parse_signal("#BCH/USDT All targets achieved 😎 سود: 72.7656% 📈 در: 1 day 15 ساعت ⏰")
    assert all_tp.message_type == "RESULT"
    assert all_tp.result is not None
    assert all_tp.result.event == "ALL_TARGETS"
    assert all_tp.result.pnl_percent == 72.7656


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


def test_invalid_level_order_is_flagged_not_silently_accepted():
    result = parse_signal("BTC/USDT LONG\nEntry: 100\nSL: 110\nTP1: 90")
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.confidence < 1.0
    assert "stop_not_below_long_entry" in signal.warnings
    assert "target_not_above_long_entry" in signal.warnings
