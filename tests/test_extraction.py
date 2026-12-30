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
    assert signal.warnings == ("missing_market_type",)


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


def test_missing_entry_is_incomplete_and_explicit_market_entry_is_valid():
    missing_entry = parse_signal(
        "$LINK SHORT LEV 25 SL 7.721 Tp list 1 7.449 2 7.374 3 7.073 @example"
    )
    assert missing_entry.message_type == "INCOMPLETE"
    assert "entry" in missing_entry.reasons
    assert missing_entry.signal is None

    market = parse_signal(
        "$LINK SHORT LEV 25 Entry: market SL 7.721 Tp list 1 7.449 2 7.374 3 7.073 @example"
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
    assert signal.warnings == ("missing_market_type",)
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
    assert signal.warnings == ("missing_market_type",)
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


def test_invalid_level_order_is_rejected_not_accepted():
    result = parse_signal("BTC/USDT LONG\nEntry: 100\nSL: 110\nTP1: 90")
    assert result.message_type == "INCOMPLETE"
    assert result.signal is None
    assert "contradictory_levels" in result.reasons
    assert "stop_not_below_long_entry" in result.reasons
    assert "target_not_above_long_entry" in result.reasons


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


def test_enter_bw_entry_label_is_supported_and_conditional_stop_rejected():
    text = (
        "$SOL LONG INIT\n\n👉🏻✔️Enter B/W : $0.20500\n\n📊Leverage :5X\n\n"
        "🕯Target $0.20934,0.21245,0.21646\n\n❌Stop Loss : $0.19954"
    )
    result = parse_signal(text)
    assert result.message_type == "SIGNAL"
    signal = result.signal
    assert signal is not None
    assert signal.symbol == "SOL" and signal.side == "LONG"
    assert signal.entry_type == "LIMIT" and signal.entries == (0.205,)
    assert signal.stop_loss == 0.19954
    assert [t.value for t in signal.targets] == [0.20934, 0.21245, 0.21646]

    conditional = parse_signal(
        "$SOL LONG INIT\n\nEnter B/W : $0.20500\n\nTarget $0.20934,0.21245\n\n"
        "Stop Loss : Close if 4H candle close below $0.19954"
    )
    assert conditional.message_type == "INCOMPLETE"
    assert conditional.signal is None
    assert "conditional_stop_loss_unsupported" in conditional.reasons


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


def test_persian_conditional_stop_and_targets_are_rejected():
    pump = parse_signal(
        "#PUMP💊\nسیگنال خرید اسپات-ارزPUMP:\n🎯استراتژی خرید پله‌ای:\n"
        "پله اول: 0.00275 دلار\nپله دوم: محدوده 0.00225 تا 0.00202 دلار\n"
        "حدضرر:تثبیت زیر0.0018\n📈در صورت واکنش مثبت به حمایت‌ها، اهداف ریکاوری "
        "می‌تونن محدوده 0.0035 و سپس 0.0040 تا 0.0043 دلار باشن."
    )
    assert pump.message_type == "INCOMPLETE"
    assert pump.signal is None
    assert "conditional_stop_loss_unsupported" in pump.reasons

    woo = parse_signal(
        "#WOO\n📊سیگنال خرید اسپات WOO-تایم‌فریم روزانه:\n"
        "📍ورود اول: محدوده0.0105\n📍ورود دوم: محدوده0.0095-0.093\n"
        "🎯اهداف قیمتی: 0.0140 – 0.0160 –0.0180\nحد ضرر: تثبیت قیمت زیر0.009"
    )
    assert woo.message_type == "INCOMPLETE"
    assert woo.signal is None
    assert "conditional_stop_loss_unsupported" in woo.reasons

    conditional_target = parse_signal(
        "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: if price reacts at resistance 120"
    )
    assert conditional_target.message_type == "INCOMPLETE"
    assert conditional_target.signal is None
    assert "conditional_targets_unsupported" in conditional_target.reasons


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
    assert signal.warnings == (
        "side_inferred_from_levels",
        "missing_quote_currency",
        "missing_asset_class",
        "missing_market_type",
    )

    ctr = parse_signal(
        "#CTR\n🩸0.017643\n🩸0.018290\nبا یک درصد تتراتون وارد بشین\n"
        "(سیگنال خرید نیست بلکه پیشنهاد بررسیه .)\nسل\n\nTp.\n"
        "🩸0.01724481\n🩸0.01707062\nSTOP\n🩸0.0192000"
    )
    assert ctr.message_type == "SIGNAL" and ctr.signal is not None
    assert ctr.signal.side == "SHORT"
    assert ctr.signal.entries == (0.017643, 0.01829)
    assert ctr.signal.stop_loss == 0.0192
    assert ctr.signal.warnings == (
        "missing_quote_currency",
        "missing_asset_class",
        "missing_market_type",
    )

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
    assert signal.warnings == ("missing_market_type",)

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
    assert note_after.signal.warnings == (
        "missing_quote_currency",
        "missing_asset_class",
        "missing_market_type",
        "conditional_stop_management_unmodeled",
    )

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
    assert result.signal.warnings == ("missing_market_type",)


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
    assert percent_target.signal.warnings == ("missing_market_type", "percentage_targets_only")

    overflow = parse_signal("#ABC/USDT LONG\nEntry: " + "9" * 400 + "\nSL: 1\nTP: 2")
    assert overflow.message_type == "INCOMPLETE" and overflow.signal is None
    assert "entry" in overflow.reasons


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

def test_result_posts_with_levels_are_not_new_signals():
    text = (
        "#BTC/USDT TP1 hit ✅ Profit: 5%\nEntry: 100\nSL: 90\nTP1: 110\nTP2: 120"
    )
    result = parse_signal(text)
    assert result.message_type == "NON_SIGNAL"
    assert result.signal is None
    assert result.reasons == ("update_or_result",)

    managed = parse_signal(
        "Trade Update:\nEntry: 101\nStop Loss: 91\nTake Profit: 111"
    )
    assert managed.message_type == "NON_SIGNAL"
    assert managed.signal is None


def test_conditional_entry_is_rejected_not_classified_as_market():
    result = parse_signal(
        "BTC/USDT LONG\nEntry: if price breaks 100\nSL: 90\nTP: 120"
    )
    assert result.message_type == "INCOMPLETE"
    assert result.signal is None
    assert "conditional_entry_unsupported" in result.reasons

    breakout = parse_signal(
        "BTC/USDT LONG\nEntry: on breakout above 100\nSL: 90\nTP: 120"
    )
    assert breakout.message_type == "INCOMPLETE" and breakout.signal is None

    explicit = parse_signal("BTC/USDT LONG\nEntry: market\nSL: 90\nTP: 120")
    assert explicit.message_type == "SIGNAL" and explicit.signal is not None
    assert explicit.signal.entry_type == "MARKET" and explicit.signal.entries == ()


def test_commentary_numbers_are_not_extracted_as_targets():
    result = parse_signal(
        "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 110\nAfter 3 days expect 50% move"
    )
    assert result.message_type == "SIGNAL" and result.signal is not None
    assert [(t.value, t.unit) for t in result.signal.targets] == [(110.0, "price")]


def test_decimal_commas_do_not_change_price_scale_silently():
    leading = parse_signal(
        "BTC/USDT LONG\nEntry: 0,123\nSL: 0,110\nTP: 0,150"
    )
    assert leading.message_type == "SIGNAL" and leading.signal is not None
    assert leading.signal.entries == (0.123,)
    assert leading.signal.stop_loss == 0.11
    assert [t.value for t in leading.signal.targets] == [0.15]

    ambiguous = parse_signal(
        "BTC/USDT LONG\nEntry: 12,5\nSL: 11,0\nTP: 15,0"
    )
    assert ambiguous.message_type == "INCOMPLETE" and ambiguous.signal is None
    assert "ambiguous_decimal_comma" in ambiguous.reasons


def test_mixed_target_units_and_contradictory_short_levels_rejected():
    mixed = parse_signal(
        "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP1: 110\nTP2: 10%"
    )
    assert mixed.message_type == "INCOMPLETE" and mixed.signal is None
    assert "mixed_target_units" in mixed.reasons

    short_bad = parse_signal(
        "ETH/USDT SHORT\nEntry: 3200\nSL: 3100\nTP: 3300"
    )
    assert short_bad.message_type == "INCOMPLETE" and short_bad.signal is None
    assert "contradictory_levels" in short_bad.reasons

    market_bad = parse_signal("BTC/USDT LONG\nEntry: market\nSL: 100\nTP: 90")
    assert market_bad.message_type == "INCOMPLETE" and market_bad.signal is None
    assert "target_not_above_stop_long" in market_bad.reasons


def test_instrument_identity_preserves_quote_market_and_asset_class():
    btc_usd = parse_signal("BTC/USD LONG\nEntry: 100\nSL: 90\nTP: 120")
    btc_usdt = parse_signal("BTC/USDT LONG\nEntry: 100\nSL: 90\nTP: 120")
    assert btc_usd.signal is not None and btc_usdt.signal is not None
    assert btc_usd.signal.base_asset == "BTC" and btc_usd.signal.quote_asset == "USD"
    assert btc_usdt.signal.base_asset == "BTC" and btc_usdt.signal.quote_asset == "USDT"
    assert btc_usd.signal.asset_class == "CRYPTO"
    assert btc_usd.signal.instrument_key != btc_usdt.signal.instrument_key
    assert btc_usd.signal.exchange is None and btc_usd.signal.market_type is None

    eur_usd = parse_signal("EUR/USD SHORT\nEntry: 1.1\nSL: 1.2\nTP: 1.0")
    eur_cad = parse_signal("EUR/CAD SHORT\nEntry: 1.1\nSL: 1.2\nTP: 1.0")
    assert eur_usd.signal is not None and eur_cad.signal is not None
    assert eur_usd.signal.asset_class == "FOREX" and eur_usd.signal.quote_asset == "USD"
    assert eur_cad.signal.asset_class == "FOREX" and eur_cad.signal.quote_asset == "CAD"
    assert eur_usd.signal.instrument_key != eur_cad.signal.instrument_key

    spot = parse_signal("BTC/USDT SPOT LONG\nEntry: 100\nSL: 90\nTP: 120")
    futures = parse_signal("BTC/USDT FUTURES LONG\nEntry: 100\nSL: 90\nTP: 120")
    perp = parse_signal(
        "BTC/USDT PERPETUAL LONG on Binance\nEntry: 100\nSL: 90\nTP: 120"
    )
    assert spot.signal and futures.signal and perp.signal
    assert spot.signal.market_type == "SPOT"
    assert futures.signal.market_type == "FUTURES"
    assert perp.signal.market_type == "PERPETUAL" and perp.signal.exchange == "BINANCE"
    assert len({spot.signal.instrument_key, futures.signal.instrument_key, perp.signal.instrument_key}) == 3

    metal = parse_signal("SILVER (XAG)/USDT SHORT\nEntry: 43.84\nSL: 44.41\nTP: 40.99")
    assert metal.signal is not None and metal.signal.asset_class == "METAL"
    assert metal.signal.base_asset == "XAG" and metal.signal.quote_asset == "USDT"

def test_negative_and_zero_prices_are_rejected_without_shifting_ranges():
    negative_entry = parse_signal("BTC/USDT LONG\nEntry: -100\nSL: -110\nTP: 120")
    assert negative_entry.message_type == "INCOMPLETE" and negative_entry.signal is None
    zero_stop = parse_signal("BTC/USDT LONG\nEntry: 100\nSL: 0\nTP: 120")
    assert zero_stop.message_type == "INCOMPLETE" and "stop_loss" in zero_stop.reasons

    spaced_range = parse_signal("BTC/USDT LONG\nEntry: 100 - 95\nSL: 90\nTP: 120")
    assert spaced_range.message_type == "SIGNAL" and spaced_range.signal is not None
    assert spaced_range.signal.entries == (100.0, 95.0)


def test_markdown_backticks_and_bold_do_not_break_entry_or_targets():
    zone = parse_signal(
        "BTC/USDT LONG\nEntry Zone: `100` - `90`\nSL: `80`\n"
        "Target 1: `120`\nTarget 2: `130`"
    )
    assert zone.message_type == "SIGNAL" and zone.signal is not None
    assert zone.signal.entry_type == "ZONE" and zone.signal.entries == (100.0, 90.0)
    assert [t.value for t in zone.signal.targets] == [120.0, 130.0]

    bold = parse_signal(
        "BAKE/USDT Short Entry: 0.091\n**Target 1**: 0.09009\n"
        "**Target 2**: 0.08918\n**Stop-Loss**: 0.09464\n"
        "Trend-Line: 0.09495"
    )
    assert bold.message_type == "SIGNAL" and bold.signal is not None
    assert [t.value for t in bold.signal.targets] == [0.09009, 0.08918]
    assert bold.signal.stop_loss == 0.09464


def test_markdown_split_decimals_are_rebuilt():
    signal = parse_signal(
        "1INCH LONG\nцена входа - по рынку, 0.048$\n"
        "цели - 0.0513, 0**.**0580\nстоп - 0.0453"
    )
    assert signal.message_type == "SIGNAL" and signal.signal is not None
    assert [t.value for t in signal.signal.targets] == [0.0513, 0.058]
    assert signal.signal.stop_loss == 0.0453


def test_hyphen_separated_target_lists_keep_every_value():
    result = parse_signal(
        "SSV/USDT LONG\nEntry: 40 - 43.12\nSL: 37.16\n"
        "TARGETS: 43.56 - 44 - 45 - 49 - 51 - 53 -57 - 63"
    )
    assert result.message_type == "SIGNAL" and result.signal is not None
    assert [t.value for t in result.signal.targets] == [
        43.56, 44.0, 45.0, 49.0, 51.0, 53.0, 57.0, 63.0,
    ]


def test_times_are_not_extracted_as_price_targets():
    result = parse_signal(
        "BTC/USDT LONG\nEntry: 100\nSL: 90\nTP1: 110\nTP2: 120\n"
        "at 10:53 the level was checked"
    )
    assert result.message_type == "SIGNAL" and result.signal is not None
    assert [t.value for t in result.signal.targets] == [110.0, 120.0]


def test_explicit_pairs_preserve_non_usd_quotes_unicode_and_special_tickers():
    era = parse_signal(
        "BUY #ERA/MNT at #BYBIT_SPOT\nSPOT TRADE\nEntry Zone: `0.19` - `0.20`\n"
        "SL: `0.18`\nTP: 0.22"
    )
    assert era.message_type == "SIGNAL" and era.signal is not None
    assert era.signal.symbol == "ERA" and era.signal.quote_asset == "MNT"
    assert era.signal.exchange == "BYBIT_SPOT" and era.signal.entry_type == "ZONE"

    chinese = parse_signal(
        "BUY #奶龙/USDT at #POLONIEX\nSPOT TRADE\nEntry Zone: `0.003` - `0.0032`\n"
        "SL: `0.0029`\nTP: 0.0035"
    )
    assert chinese.message_type == "SIGNAL" and chinese.signal is not None
    assert chinese.signal.symbol == "奶龙" and chinese.signal.quote_asset == "USDT"

    for raw, base in (("#PERP/USDT", "PERP"), ("#STOP/USDT", "STOP"), ("#1/USDT", "1")):
        result = parse_signal(
            f"BUY {raw} at #KUCOIN\nEntry Zone: `1.20` - `1.30`\nSL: `1.10`\nTP: 1.40"
        )
        assert result.message_type == "SIGNAL" and result.signal is not None
        assert result.signal.symbol == base and result.signal.quote_asset == "USDT"

    drift = parse_signal(
        "$DRIFT / $USDT Entry: Market Direction: Long Stop loss: 0.00981 "
        "Leverage: 20x TP1: 0.01309"
    )
    assert drift.message_type == "SIGNAL" and drift.signal is not None
    assert drift.signal.symbol == "DRIFT" and drift.signal.quote_asset == "USDT"


def test_concatenated_pairs_include_crypto_metal_and_forex():
    for text, base, quote, asset_class in (
        ("APEUSDT LONG\nEntry: 2.20 - 2.14\nSL: 2.09\nTP: 2.24", "APE", "USDT", "CRYPTO"),
        ("RIFUSDT Entry: 0.0892 Target 1: 0.0901 Stop loss 1: 0.0870", "RIF", "USDT", "CRYPTO"),
        ("Xauusd Buy Entry 1868 Tp 1 : 1888 Sl : 1838", "XAU", "USD", "METAL"),
        ("GBPJPY Sell Entry: 135.311 Tp: 132.300 Sl: 137.423", "GBP", "JPY", "FOREX"),
    ):
        result = parse_signal(text)
        assert result.message_type == "SIGNAL" and result.signal is not None
        assert (result.signal.base_asset, result.signal.quote_asset, result.signal.asset_class) == (
            base, quote, asset_class,
        )


def test_exchange_placeholders_are_not_venues_and_real_venues_are_kept():
    placeholder = parse_signal(
        "APT/USDT LONG\nExchange : Future\nEntry: 7.3\nStop: 7.1\nTP: 7.5"
    )
    assert placeholder.message_type == "SIGNAL" and placeholder.signal is not None
    assert placeholder.signal.exchange is None and placeholder.signal.market_type == "FUTURES"

    any_exchange = parse_signal(
        "APT/USDT LONG\nEXCHANGE: Any\nEntry Point: 12.62 - 14.54\n"
        "Take profit: 16.11\nStop loss: 10.63"
    )
    assert any_exchange.signal is not None and any_exchange.signal.exchange is None

    blank = parse_signal(
        "AXS/USDT LONG\nExchange : \nEntry Target :\n1) 7.855\n2) 7.77\n"
        "Take Profit Target\n1) 8.0\nStop Loss :\n1) 7.6"
    )
    assert blank.signal is not None and blank.signal.exchange is None

    for venue in ("HUOBI.PRO", "OKEX", "BINANCE_US", "KRAKEN"):
        result = parse_signal(
            f"BUY #BTC/USDT at #{venue}\nEntry: 100\nSL: 90\nTP: 120"
        )
        assert result.signal is not None and result.signal.exchange == venue


def test_multiline_numbered_and_bare_entry_lists_keep_all_entries():
    numbered = parse_signal(
        "#BNB/USDT. #SHORT\nEntry Price:\n\n1) 688.580\n2) 709.237\n\n"
        "Targets:\n1) 684.546\n2) 670.011\n\nStop Loss: 731.960"
    )
    assert numbered.message_type == "SIGNAL" and numbered.signal is not None
    assert numbered.signal.entry_type == "STAGED" and numbered.signal.entries == (688.58, 709.237)

    continuation = parse_signal(
        "#EGLD\nسل\n\nورود\n55.39\n57.59\n\nتارگت\n55.00\n54.50\n\nحد ضرر\n58.15"
    )
    assert continuation.message_type == "SIGNAL" and continuation.signal is not None
    assert continuation.signal.side == "SHORT"
    assert continuation.signal.entries == (55.39, 57.59)
    assert [t.value for t in continuation.signal.targets] == [55.0, 54.5]


def test_persian_market_words_require_explicit_market_context():
    spot = parse_signal(
        "ارز: BTC/USDT\nجهت: خرید\nبازار: اسپات\nنقطه ورود: 48042.61\n"
        "حد سود: 49003.46\nحد ضرر: 44468"
    )
    assert spot.message_type == "SIGNAL" and spot.signal is not None
    assert spot.signal.market_type == "SPOT"

    futures = parse_signal(
        "ارز: XLM/USDT\nجهت: LONG\nبازار: فیوچرز | اهرم: 3x\n"
        "قیمت مرجع ورود: 0.11469\nحد سود: 0.11699\nحد ضرر: 0.11192"
    )
    assert futures.message_type == "SIGNAL" and futures.signal is not None
    assert futures.signal.market_type == "FUTURES"

    promo_footer = parse_signal(
        "SEI SHORT\nцена входа - 0.06000-0.06112$\nцели - 0.05934, 0.05573\n"
        "стоп - 0.06386\n400$ на спот за регистрацию"
    )
    assert promo_footer.message_type == "SIGNAL" and promo_footer.signal is not None
    assert promo_footer.signal.market_type is None


def test_persian_updates_and_results_are_not_new_signals():
    update = parse_signal(
        "**#LINK** **آپدیت سیگنال لانگ LINK**\n"
        "دو نقطه ورود فعال شده و ورود جدید روی 11.95$ قرار گرفته است.\n"
        "میانگین به‌طور کامل خارج شده است.\n"
        "اهداف جدید: 12.1 - 12.3 - 12.5 دلار\nحد ضرر: 11.62$"
    )
    assert update.message_type == "NON_SIGNAL"

    status = parse_signal(
        "معامله دوم E7 SELL\nستاپ E7 فروش در ساعت 10:45 تأیید شد.\n"
        "Entry 1: 4024.23\nEntry 2: 4029.39\nSL: 4034.55\n"
        "TP1: 4013.91\nورود اول فعال شده است:\nدر ساعت 10:53"
    )
    assert status.message_type == "NON_SIGNAL"

    result = parse_signal(
        "**هدف سود COTI/USDT محقق شد**\nبازار: فیوچرز\n"
        "ورود مرجع: 0.005798\nحد سود: 0.005915"
    )
    assert result.message_type == "NON_SIGNAL"


def test_promo_footer_does_not_discard_a_complete_signal():
    result = parse_signal(
        "#WAVES/USDT Binance Futures, Bybit USDT Leverage = 5x "
        "Long = 1.997 Target = 2.0179685 Stop = 1.9161215 "
        "Join the premium channel today at www.fierytrading.com"
    )
    assert result.message_type == "SIGNAL" and result.signal is not None
    assert result.signal.symbol == "WAVES" and result.signal.market_type == "FUTURES"
    assert result.signal.stop_loss == 1.9161215

    promo_only = parse_signal(
        "Not every crypto exchange offers forex trading. Want to follow along with "
        "setups like this EUR/CAD trade? Sign up through https://example.com/partner"
    )
    assert promo_only.message_type == "NON_SIGNAL"
