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


def test_set_tp_targets_and_second_entry_are_kept():
    frax = parse_signal(
        "#FRAX/USDT\n\n#LONG\n\nLEVERAGE 20x\n\nENTRY 0.3660 - 0.3550\n\n"
        "SET TP1 0.3750\nSET TP2 0.4000\nSET TP3 0.4450\n\nSL 0.3450"
    )
    assert frax.message_type == "SIGNAL"
    assert frax.signal is not None
    assert frax.signal.symbol == "FRAX" and frax.signal.side == "LONG"
    assert [t.value for t in frax.signal.targets] == [0.375, 0.4, 0.445]

    cati = parse_signal(
        "$CATI/USDT\n\n$LONG\n\nLEVERAGE: 25x\n\nENTRY PRICE: 0.05040\n"
        "2nd ENTRY: 0.04950\n-----\nTAKE- PROFIT\n\n"
        "0.05170 - 0.05300- 0.05500\n\nSTOP LOSS: 0.04750"
    )
    assert cati.message_type == "SIGNAL"
    assert cati.signal is not None
    assert cati.signal.entry_type == "STAGED"
    assert cati.signal.entries == (0.0504, 0.0495)
    assert cati.signal.stop_loss == 0.0475
    assert [t.value for t in cati.signal.targets] == [0.0517, 0.053, 0.055]


def test_numbered_entry_block_keeps_all_entries():
    result = parse_signal(
        "💎 #Free Signal\n\n🟢 Long\n\n #XTZ/USDT\n\nEntry : \n\n"
        "1) 0.189300\n2) 0.183621\n\nTargets:\n\n"
        "1) 0.190387\n2) 0.194341\n3) 0.198296\n4) 0.202250\n\n"
        "🛑 Stop  : 0.177374\n\nLeverage: 10x (isolated)"
    )
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.symbol == "XTZ" and signal.side == "LONG"
    assert signal.entry_type == "STAGED"
    assert signal.entries == (0.1893, 0.183621)
    assert signal.stop_loss == 0.177374
    assert [t.value for t in signal.targets] == [0.190387, 0.194341, 0.198296, 0.20225]


def test_scalp_trade_and_buying_setup_formats():
    eth = parse_signal(
        "✅ SCALP TRADE - ETH\n🏮 TYPE - LONG\n\n"
        "👉 ENTRY - $1400 - $1370\n"
        "👉 TARGET - $1410, $1420, $1430, $1440 & $1460+\n"
        "👉 SL - $1340\n\n🚨LEVERAGE - 10x"
    )
    assert eth.message_type == "SIGNAL"
    assert eth.signal is not None
    assert eth.signal.symbol == "ETH" and eth.signal.side == "LONG"
    assert eth.signal.entry_type == "STAGED"
    assert eth.signal.entries == (1400.0, 1370.0)
    assert eth.signal.stop_loss == 1340.0
    assert [t.value for t in eth.signal.targets] == [1410, 1420, 1430, 1440, 1460]

    hype = parse_signal(
        "✅ SCALP TRADE - HYPE\n🏮 TYPE - LONG\n\n"
        "👉 ENTRY - $62 - $61\n👉 TARGET - $62.6, $63, $63.5\n👉 SL - $59\n\n🚨LEVERAGE - 10x"
    )
    assert hype.message_type == "SIGNAL" and hype.signal is not None
    assert hype.signal.symbol == "HYPE"

    ar = parse_signal(
        "$AR BUYING SETUP\n\nEntry: CMP till 1.945\nTP: 2.620\nSL: 1.854\n\n"
        "Look like calm before noise in this coin."
    )
    assert ar.message_type == "SIGNAL"
    signal = ar.signal
    assert signal is not None
    assert signal.symbol == "AR" and signal.side == "LONG"
    assert signal.entry_type == "LIMIT" and signal.entries == (1.945,)
    assert signal.stop_loss == 1.854
    assert [t.value for t in signal.targets] == [2.62]


def test_enter_bw_entry_label_is_supported():
    result = parse_signal(
        "$SOL LONG INIT\n\n👉🏻✔️Enter B/W : $0.20500\n\n📊Leverage :5X\n\n"
        "🕯Target $0.20934,0.21245,0.21646\n\n"
        "❌Stop Loss : Close if 4H candle close below $0.19954"
    )
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.symbol == "SOL" and signal.side == "LONG"
    assert signal.entry_type == "LIMIT" and signal.entries == (0.205,)
    assert signal.stop_loss == 0.19954
    assert [t.value for t in signal.targets] == [0.20934, 0.21245, 0.21646]


def test_update_posts_are_not_parsed_as_new_signals():
    op_update = parse_signal(
        "#OP/USDT 💥\nSell Short 🔽\nآپدیت معامله:\n"
        "💵میانگین ورود جدید: 0.0616\n🎯اهداف جدید:\n"
        "0.0610 – 0.0600 – 0.0595\n🔴حدضرر جدید:0.0640\n(تثبیت کندلی 4H)"
    )
    assert op_update.message_type == "NON_SIGNAL"
    assert op_update.reasons == ("update_post",)

    eth_update = parse_signal(
        "#ETH🪙\nآپدیت معامله لانگETH:\nلانگ اتریوم حدود 30%سود با اهرم 20 داد\n"
        "📍ورود جدید پس از میانگین: محدوده 1970 دلار\n"
        "🎯اهداف جدید:1990 – 2020 – 2050\n"
        "حد ضرر: کلوز کندل 4 ساعته زیر 1915 دلار"
    )
    assert eth_update.message_type == "NON_SIGNAL"
    assert eth_update.reasons == ("update_post",)

    btc_update = parse_signal(
        "BTC Trade Update:\nNew Long Setup at $78,577\n"
        "🟢 BTC long from 75,982.9: We booked partial profits at 1R.\n"
        "Entry: 78,577.4\nStop Loss: 75,434.0\nTake Profit: 87,038.4"
    )
    assert btc_update.message_type == "NON_SIGNAL"
    assert btc_update.reasons == ("update_post",)

    dual = parse_signal(
        "ETH UPDATE 📊\nETH/USDT — SHORT\nEntry: 1,856\nStop Loss: 1,976\nTake Profit: 1,493\n"
        "ETH/USDT — LONG\nEntry: 1,921\nStop Loss: 1,805\nTake Profit: 2,613"
    )
    assert dual.message_type == "NON_SIGNAL"
    assert dual.reasons == ("update_post",)

    normal = parse_signal("BTC/USDT LONG\nEntry: 52938\nStop Loss: 48000\nTake Profit: 60000")
    assert normal.message_type == "SIGNAL"


def test_all_markets_symbols_and_prose_promo_is_ignored():
    silver = parse_signal(
        "SILVER (XAG)/USDT SHORT\n\nEntry: 43.84\n\nTake Profit: 40.99\n\nStop Loss: 44.41"
    )
    assert silver.message_type == "SIGNAL"
    assert silver.signal is not None
    assert silver.signal.symbol == "XAG" and silver.signal.side == "SHORT"
    assert silver.signal.entries == (43.84,)
    assert silver.signal.stop_loss == 44.41
    assert [t.value for t in silver.signal.targets] == [40.99]

    eur = parse_signal(
        "EUR /CAD USDT  - SHORT SETUP\n\nEntry: 1.57264\nStop Loss: 1.57735\nTake Profit: 1.54907"
    )
    assert eur.message_type == "SIGNAL"
    assert eur.signal is not None
    assert eur.signal.symbol == "EUR" and eur.signal.side == "SHORT"
    assert eur.signal.entries == (1.57264,)
    assert eur.signal.stop_loss == 1.57735
    assert [t.value for t in eur.signal.targets] == [1.54907]

    promo = parse_signal(
        "Not every crypto exchange offers forex trading. Want to follow along with setups "
        "like this EUR/CAD trade? Sign up through https://example.com/partner"
    )
    assert promo.message_type == "NON_SIGNAL"


def test_digit_leading_symbols_are_parsed():
    one_inch = parse_signal(
        "❗️СИГНАЛ\n\n🗯 1INCH LONG 📈\n\nплечо - 20-50x\n"
        "цена входа - по рынку, 0.048$\nцели - 0.0513, 0.0580\nстоп - 0.0453"
    )
    assert one_inch.message_type == "SIGNAL"
    signal = one_inch.signal
    assert signal is not None
    assert signal.symbol == "1INCH" and signal.side == "LONG"
    assert signal.entry_type == "MARKET" and signal.entries == (0.048,)
    assert signal.stop_loss == 0.0453
    assert [t.value for t in signal.targets] == [0.0513, 0.058]
    assert signal.leverage == "20-50x"

    cat = parse_signal(
        "⚜️ 1000CAT - SHORT\n\n🛒 Entry: 0.001135 - 0.001150\n\n"
        "🎯 Targets: 0.001116 - 0.001090 - 0.001060 - 0.001030\n\n"
        "🔺 Stoploss: 0.001160"
    )
    assert cat.message_type == "SIGNAL"
    signal = cat.signal
    assert signal is not None
    assert signal.symbol == "1000CAT" and signal.side == "SHORT"
    assert signal.entry_type == "ZONE"
    assert signal.entries == (0.001135, 0.00115)
    assert signal.stop_loss == 0.00116
    assert [t.value for t in signal.targets] == [0.001116, 0.00109, 0.00106, 0.00103]


def test_persian_staged_entries_and_attached_stop_number():
    pump = parse_signal(
        "#PUMP💊\nسیگنال خرید اسپات-ارزPUMP:\n🎯استراتژی خرید پله‌ای:\n"
        "پله اول: 0.00275 دلار\nپله دوم: محدوده 0.00225 تا 0.00202 دلار\n"
        "حدضرر:تثبیت زیر0.0018\n📈در صورت واکنش مثبت به حمایت‌ها، اهداف ریکاوری "
        "می‌تونن محدوده 0.0035 و سپس 0.0040 تا 0.0043 دلار باشن."
    )
    assert pump.message_type == "SIGNAL"
    signal = pump.signal
    assert signal is not None
    assert signal.symbol == "PUMP" and signal.side == "LONG"
    assert signal.entry_type == "STAGED"
    assert signal.entries == (0.00275, 0.00225, 0.00202)
    assert signal.stop_loss == 0.0018
    assert [t.value for t in signal.targets] == [0.0035, 0.004, 0.0043]
    assert signal.warnings == ()

    woo = parse_signal(
        "#WOO\n📊سیگنال خرید اسپات WOO-تایم‌فریم روزانه:\n"
        "📍ورود اول: محدوده0.0105\n📍ورود دوم: محدوده0.0095-0.093\n"
        "🎯اهداف قیمتی: 0.0140 – 0.0160 –0.0180\nحد ضرر: تثبیت قیمت زیر0.009"
    )
    assert woo.message_type == "SIGNAL"
    signal = woo.signal
    assert signal is not None
    assert signal.symbol == "WOO" and signal.side == "LONG"
    assert signal.entries == (0.0105, 0.0095, 0.093)
    assert signal.stop_loss == 0.009
    assert [t.value for t in signal.targets] == [0.014, 0.016, 0.018]
    assert "target_not_above_long_entry" in signal.warnings


def test_btc_tat_emoji_bullet_tp_dot_format():
    power = parse_signal(
        "#POWER\n\n"
        "دوستان سیگنال برای اهرم ۳ میباشد و با دو درصد از سرمایتون وارد بشین ، "
        "ورود اول با مارکت هستش و پله دوم حدود ۱۲ درصد پایین‌تر است .\n\n"
        "😍0.012435\n😋0.011250\n\nTp.\n\n"
        "✅0.01315\n🎉0.01355\n💰0.01409\n🥂0.01465\n😱0.01524\n🚀0.01600\n\n"
        "STOP\n🔻0.009800"
    )
    assert power.message_type == "SIGNAL"
    signal = power.signal
    assert signal is not None
    assert signal.symbol == "POWER" and signal.side == "LONG"
    assert signal.entry_type == "STAGED"
    assert signal.entries == (0.012435, 0.01125)
    assert signal.stop_loss == 0.0098
    assert [t.value for t in signal.targets] == [0.01315, 0.01355, 0.01409, 0.01465, 0.01524, 0.016]
    assert signal.warnings == ("side_inferred_from_levels",)

    ctr = parse_signal(
        "#CTR\n🩸0.017643\n🩸0.018290\nبا یک درصد تتراتون وارد بشین\n"
        "(سیگنال خرید نیست بلکه پیشنهاد بررسیه .)\nسل\n\nTp.\n"
        "🩸0.01724481\n🩸0.01707062\nSTOP\n🩸0.0192000"
    )
    assert ctr.message_type == "SIGNAL" and ctr.signal is not None
    assert ctr.signal.side == "SHORT"
    assert ctr.signal.entries == (0.017643, 0.01829)
    assert ctr.signal.stop_loss == 0.0192
    assert ctr.signal.warnings == ()

    btc = parse_signal(
        "#BTC\nدوستان سیگنال برای اهرم ۳ میباشد .\n\n😍46.683.1\n😋41.000.00\n\n"
        "Tp.\n✅48173.13\n🎉49618.32\n\nSTOP\n🔻36.000.00"
    )
    assert btc.message_type == "SIGNAL" and btc.signal is not None
    assert btc.signal.symbol == "BTC" and btc.signal.side == "LONG"
    assert btc.signal.entries == (46683.1, 41000.0)
    assert btc.signal.stop_loss == 36000.0
    assert [t.value for t in btc.signal.targets] == [48173.13, 49618.32]


def test_topsignal_numbered_entries_and_persian_percent_are_kept_clean():
    text = (
        "🪙 ارز: BTC/USDT\n🔴 جهت معامله: SHORT\n\n"
        "🎯 نقاط ورود:\n1️⃣ 46350\n2️⃣ 46400\n\n"
        "🛑 حد ضرر: 47300\n\n🎯 تارگت‌ها:\n"
        "1️⃣ 46100\n2️⃣ 45900\n3️⃣ 45700\n4️⃣ 45500\n\n"
        "💰 4 درصد ولت\n⚠️ مدیریت سرمایه، حد سود و حد ضرر را حتماً رعایت کنید."
    )
    result = parse_signal(text)
    assert result.message_type == "SIGNAL" and result.signal is not None
    signal = result.signal
    assert signal.symbol == "BTC" and signal.side == "SHORT"
    assert signal.entry_type == "STAGED"
    assert signal.entries == (46350.0, 46400.0)
    assert signal.stop_loss == 47300.0
    assert [t.value for t in signal.targets] == [46100.0, 45900.0, 45700.0, 45500.0]
    assert signal.warnings == ()

    morpho = parse_signal(
        "🪙 ارز: MORPHO/USDT\n🟢 جهت معامله: LONG\n"
        "🎯 نقطه ورود: 1.714\n🛑 حد ضرر: 1.64\n"
        "🎯 تارگت‌ها:\n1️⃣ 1.73\n2️⃣ 1.76\n3️⃣ 1.79\n4️⃣ 1.83\n\n"
        "💰 ۳ درصد ولت"
    )
    assert morpho.message_type == "SIGNAL" and morpho.signal is not None
    assert [t.value for t in morpho.signal.targets] == [1.73, 1.76, 1.79, 1.83]


def test_lowercase_title_symbol_and_earlier_target_label_win():
    eden = parse_signal(
        "Eden long\n\nEntry:0.1660\n\nTargets\n0.17\n0.17.5\n0.18\n0.183\n\n"
        "⛔️stop:0.15\n\n💰 ۳ درصد ولت"
    )
    assert eden.message_type == "SIGNAL" and eden.signal is not None
    assert eden.signal.symbol == "EDEN" and eden.signal.side == "LONG"
    assert eden.signal.entries == (0.166,)
    assert eden.signal.stop_loss == 0.15
    assert [t.value for t in eden.signal.targets] == [0.17, 0.18, 0.183]

    note_after = parse_signal(
        "💎APT – LONG\n\nEntry: 0.3557\n\n📈 Targets:\n\n0.3593\n0.3654\n"
        "0.3720\n0.3932\n\n🔽 Stop Loss: 0.3383\n\n"
        "✍️ After the first take profit, move the stop loss to entry."
    )
    assert note_after.message_type == "SIGNAL" and note_after.signal is not None
    assert [t.value for t in note_after.signal.targets] == [0.3593, 0.3654, 0.372, 0.3932]
    assert note_after.signal.warnings == ()

    prose = parse_signal("esports long")
    assert prose.message_type == "INCOMPLETE"
    assert prose.reasons[0] == "symbol"


def test_persian_side_words_are_not_matched_inside_longer_words():
    seller = parse_signal("#ABC/USDT\nEntry: 10\nSL: 9\nTP1: 12\nفروشنده")
    assert seller.message_type == "SIGNAL" and seller.signal is not None
    assert seller.signal.side == "LONG"
    assert "side_inferred_from_levels" in seller.signal.warnings

    buyer = parse_signal("#ABC/USDT\nEntry: 10\nSL: 11\nTP1: 8\nخریداران")
    assert buyer.message_type == "SIGNAL" and buyer.signal is not None
    assert buyer.signal.side == "SHORT"
    assert "side_inferred_from_levels" in buyer.signal.warnings


def test_usd_fiat_base_and_structural_symbol_words():
    usd_jpy = parse_signal("USD/JPY SHORT\nEntry: 150\nSL: 151\nTP: 148")
    assert usd_jpy.message_type == "SIGNAL" and usd_jpy.signal is not None
    assert usd_jpy.signal.symbol == "USD" and usd_jpy.signal.side == "SHORT"

    prefixed_structural = parse_signal("LONG/USDT LONG\nEntry: 100\nSL: 90\nTP: 110")
    assert prefixed_structural.message_type == "INCOMPLETE"
    assert "symbol" in prefixed_structural.reasons

    coinbase_news = parse_signal("Coinbase listed this token\nLONG Entry: 100 SL: 90 TP: 110")
    assert coinbase_news.message_type == "INCOMPLETE"
    assert "symbol" in coinbase_news.reasons


def test_target_markers_keep_price_after_unpunctuated_tp_labels():
    result = parse_signal(
        "ZEC/USDT 📈 LONG\n🛫Entry zone: 824.39 - 806.71\n"
        "💰TP1 842.07\n💰TP2 877.43\n💰TP3 948.15\n✖️SL 735.99\n"
        "〽Leverage: Isolated 2x"
    )
    assert result.message_type == "SIGNAL" and result.signal is not None
    assert [t.value for t in result.signal.targets] == [842.07, 877.43, 948.15]
    assert result.signal.warnings == ()


def test_numbers_accept_leading_dot_and_end_period_but_not_percent_allocation():
    leading = parse_signal("#ICNT/USDT LONG\nEntry: 0.3670\nSL: .3400\nTP: 0.38")
    assert leading.message_type == "SIGNAL" and leading.signal is not None
    assert leading.signal.stop_loss == 0.34

    terminal = parse_signal("#ARIA/USDT LONG\nEntry: 0.3130\nTP: 0.33\nStop Loss: 0.2700.")
    assert terminal.message_type == "SIGNAL" and terminal.signal is not None
    assert terminal.signal.stop_loss == 0.27

    percent_stop = parse_signal("#ABC/USDT LONG\nEntry: 100\nSL: 2 درصد\nTP: 120")
    assert percent_stop.message_type == "INCOMPLETE"
    assert "stop_loss" in percent_stop.reasons

    percent_target = parse_signal("#ABC/USDT LONG\nEntry: 100\nSL: 90\nTP: 10٪")
    assert percent_target.message_type == "SIGNAL" and percent_target.signal is not None
    assert [(t.value, t.unit) for t in percent_target.signal.targets] == [(10.0, "percent")]
    assert percent_target.signal.warnings == ("percentage_targets_only",)

    overflow = parse_signal("#ABC/USDT LONG\nEntry: " + "9" * 400 + "\nSL: 1\nTP: 2")
    assert overflow.message_type == "SIGNAL" and overflow.signal is not None
    assert overflow.signal.entry_type == "MARKET"
    assert overflow.signal.entries == ()
    assert overflow.signal.stop_loss == 1.0


def test_chart_only_or_missing_targets_are_incomplete_not_signals():
    chart_only = parse_signal(
        "#BTC/USDT LONG\nEntry: 100\nSL: 90\nTake Profit: as marked on the chart"
    )
    assert chart_only.message_type in ("INCOMPLETE", "NON_SIGNAL") and chart_only.signal is None
    assert "targets" in chart_only.reasons

    pending = parse_signal("#ABC/USDT LONG\nEntry: 10\nSL: 9\nTP: tbd")
    assert pending.message_type == "INCOMPLETE" and pending.signal is None
    assert "targets" in pending.reasons

    percent = parse_signal("#ABC/USDT LONG\nEntry: 100\nSL: 90\nTP: 20%")
    assert percent.message_type == "SIGNAL" and percent.signal is not None
    assert [(t.value, t.unit) for t in percent.signal.targets] == [(20.0, "percent")]


def test_numbered_entry_values_on_next_line_are_kept():
    result = parse_signal(
        "#ABC/USDT LONG\nEntry 1:\n0.5\nEntry 2:\n0.4\nSL: 0.3\nTP: 0.7"
    )
    assert result.message_type == "SIGNAL" and result.signal is not None
    assert result.signal.entry_type == "STAGED"
    assert result.signal.entries == (0.5, 0.4)
