"""Deterministic, rule-based extraction of trading signals from message text.

The parser works on a normalized copy of the message. Numbers come from the
message text itself; when a post does not state the direction, it can be
inferred from the stop and target levels.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import replace
from typing import Any

from .models import ExtractedSignal, ParseResult, Target
from .normalize import normalize_text

_SYMBOL_BLACKLIST = {
    "FREE", "SIGNAL", "SIGNALS", "VIP", "FUTURE", "FUTURES", "SPOT", "LONG", "SHORT",
    "BUY", "SELL", "TP", "TP1", "TP2", "TP3", "TP4", "TP5", "TP6", "SL", "ENTRY",
    "TARGET", "TARGETS", "STOP", "LOSS", "LEVERAGE", "CROSS", "ISOLATED", "NEW",
    "ALERT", "UPDATE", "RESULT", "PROFIT", "RISK", "TRADE", "TRADING", "CRYPTO",
    "MARKET", "NEWS", "USDT", "USD", "USDC", "COIN", "BINGX", "BYBIT", "BINANCE",
    "OKX", "BITGET", "MEXC", "KUCOIN", "TAKE", "LIMIT", "ZONE", "RANGE",
    "DAY", "DAILY", "SCALP", "SCALPING", "SWING", "LONGTERM", "SHORTTERM",
    "POWER", "STRONG", "SETUP", "TYPE",
}
_HARD_SYMBOL_BLACKLIST = {
    "LONG", "SHORT", "BUY", "SELL", "SIGNAL", "SIGNALS", "VIP", "FUTURE", "FUTURES",
    "SPOT", "TP", "SL", "ENTRY", "ENTRIES", "TARGET", "TARGETS", "LOSS",
    "LEVERAGE", "TRADE", "TRADING", "SETUP", "TYPE",
}

_NUMBER_RE = re.compile(r"(?<![\w.\\])(\d+(?:\.\d+)?|\.\d+)(?![\w.])")

_ENTRY_LABEL_RE = re.compile(
    r"(?i)(?:"
    r"(?:entry|entries)\s*(?:price|zone|point|targets?|range|now|area)?"
    r"|enter\s*(?:at|now|b\s*/\s*w)?"
    r"|buy\s+at"
    r"|نقطه\s*ورود|نقاط\s*ورود|محدوده\s*ورود|قیمت\s*ورود|\bورود\b"
    r"|точка\s*входа|цена\s*входа|\bвход\b"
    r")\s*(?:(?:#?\d+)\s*(?=[:：\)\-–(])\s*)?[:：=\-]?\s*"
)
_DIRECT_ENTRY_RE = re.compile(r"(?i)\b(?:long|short|buy|sell)\b\s*[=:]\s*(?=\d)")

_ENTRY_END_RE = re.compile(
    r"(?i)(?:[\n]|🎯|✅|🛑|📌|📈|📉|💰|🔖|⚠️|⛔|➖{2,}|={2,}|"
    r"\b(?:targets?|take[\s\-]*profits?|tp\d*|stop[\s\-]*loss|stoploss|\bsl\b|\bstop\b|"
    r"leverage|lev\b|margin|risk|current\s*ask|"
    r"تارگت|هدف|حد\s*سود|حد\s*ضرر|استاپ|اهرم|حجم|ریسک|قیمت\s*فعلی|"
    r"тейк|цел|стоп|плечо|депозит|марафон|фиксируем)\b)"
)

_STOP_LABEL_RE = re.compile(
    r"(?i)(?:(?<![A-Za-z0-9#])stop\s*targets?|(?<![A-Za-z0-9#])stop[\s\-]*loss|"
    r"(?<![A-Za-z0-9#])stoploss|(?<![A-Za-z0-9#])stop\b|(?<![A-Za-z0-9#])sl\b|"
    r"حد\s*ضرر|حدضرر|استاپ(?:\s*لاس)?|стоп[\s\-]*лосс|стоп)"
    r"\s*(?:(?:\d+)\s*(?=[:：\)\-–(])\s*)?[:：=\-]?\s*"
)
_STOP_END_RE = re.compile(
    r"(?i)(?:[\n]|✅|🛑|🎯|📌|💰|⚠️|⛔|➖{2,}|={2,}|"
    r"\b(?:leverage|lev\b|margin|risk|targets?|take[\s\-]*profits?|tp\d*|entry|"
    r"تارگت|هدف|حد\s*سود|اهرم|حجم|ریسک|ورود|тейк|цел|плечо|вход|фиксируем)\b)"
)

_TARGET_LABEL_RE = re.compile(
    r"(?i)(?:take[\s\-]*profit(?:s|\s*targets?)?|profit\s*targets?|targets?|"
    r"(?<![A-Za-z0-9])tp(?:\s*\d+)?(?![\d.])|"
    r"تارگت|اهداف|هدف(?:\s*سود)?|حد\s*سود|نقاط\s*برداشت|"
    r"тейк(?:и)?|цел(?:и|ь))\s*(?:(?:\d+)\s*(?=[:：\)\-–(])\s*)?[:：=\-]?\s*"
)
_TARGET_END_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:stop[\s\-]*loss|stoploss|\bstop\b|\bsl\b|leverage|lev\b|margin|risk|"
    r"manage(?:ment)?|note|not\s+financial|contact|partner|join|vip|signal\s+score|"
    r"trend(?:[\s\-]*line)?|accuracy|выделил|актуальн\w*|trade\s+now|entry|entries|ورود|вход|"
    r"after|before|within|expect(?:ed|s)?|wait|watch|move|trail(?:ing)?|"
    r"breakeven|break-even|"
    r"if|when|once|unless|until|"
    r"بعد|پس\s*از|اگر|وقتی|در\s*صورت|"
    r"после|если|ожида\w*|"
    r"حد\s*ضرر|استاپ|اهرم|ریسک|حجم|مدیریت|عضو|لینک|کانال|ساعت|تاریخ|زمان|"
    r"стоп|плечо|депозит|марафон|R\s*:\s*R|\brr\b)\b"
    r"|➖{3,}|={3,}|—{2,}|@[A-Za-z0-9_]{3,}|📌|⚠️|⛔|🛑|🔴"
    r")"
)
_TARGET_MARKERS_RE = re.compile(
    r"(?i)(?:take[\s\-]*profit(?:s)?|profit\s*targets?|targets?|"
    r"(?<![A-Za-z0-9])tp(?:\s*\d+)?|"
    r"تارگت|هدف|тейк\w*|цел\w*)\s*"
    r"(?:(?:#?\d+)\s*(?=[:：\)\-–(]))?\s*[:：=\-]?"
)
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[%٪]")

_SIDE_PRIORITY_RE = re.compile(
    r"(?i)(?:signal\s*type|direction|side|position|جهت(?:\s*معامله)?|نوع\s*معامله|"
    r"направление|тип)\s*[:：\-]?\s*([^\n]{0,45})"
)
_SIDE_PAIR_RE = re.compile(
    r"(?i)(?:buy|sell)\s*\(\s*(long|short)\s*\)|(long|short)\s*\(\s*(buy|sell)\s*\)"
)
_SIDE_TOKEN_RE = re.compile(
    r"(?i)(?<![A-Za-zА-Яа-яЁё\u0600-\u06FF])"
    r"(?:long|short|buy|sell|لانگ|شورت|خرید|فروش|лонг|шорт|покупка|продажа)"
    r"(?![A-Za-zА-Яа-яЁё\u0600-\u06FF])"
)

_EXPLICIT_SYMBOL_RE = re.compile(
    r"(?i)(?:coin|asset|token|pair|pairs|symbol|instrument|نماد|ارز|توکن|جفت|монета)\b"
    r"\s*[:：]?\s*\[?\s*\$?#?([A-Za-z0-9]{1,20})\s*\]?"
    r"(?:\s*[/\-]\s*([A-Za-z0-9]{2,8}))?"
)
_CRYPTO_QUOTES = {
    "USDT", "USDC", "USD", "BUSD", "FDUSD", "TUSD", "USDE", "USDQ", "XUSD", "USD1",
    "DAI", "BTC", "ETH", "BNB", "SOL", "MNT",
}
_FIAT_CODES = {
    "USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CHF", "NZD", "CNY", "TRY", "INR",
    "SEK", "NOK", "BRL", "PLN",
}
_METAL_CODES = {"XAU", "XAG", "XPT", "XPD"}
_COMMODITY_CODES = {"WTI", "BRENT", "NG", "OIL", "GAS", "GOLD", "SILVER", "COPPER"}
_QUOTE_CODES = sorted(_CRYPTO_QUOTES | _FIAT_CODES | _METAL_CODES, key=len, reverse=True)
_QUOTE_PATTERN = "|".join(_QUOTE_CODES)
_PAIR_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:[#$][ \t]*)?(?P<base>[^\W_]{1,20})[ \t]*(?:/+|-)[ \t]*"
    r"(?:[#$][ \t]*)?(?P<quote>[A-Za-z0-9]{2,8})\b",
    re.UNICODE,
)
_ALIAS_PAIR_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])([A-Za-z]{3,12})\s*\(\s*([A-Za-z0-9]{2,15})\s*\)\s*/\s*"
    r"(" + _QUOTE_PATTERN + r")\b"
)
_FIAT_PAIR_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Z]{3})\s*/\s*([A-Z]{3})\b"
)
_CONCAT_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9\u0600-\u06FF]{2,24})(?![A-Za-z0-9])")
_KNOWN_EXCHANGES = (
    "BINANCE", "BINANCE_FUTURES", "BINANCE_US", "BINANCEUS", "BYBIT", "BYBIT_SPOT",
    "OKX", "OKX_FUTURES", "OKEX", "BITGET", "BITGET_FUTURES", "MEXC", "KUCOIN",
    "KUCOIN_FUTURES", "GATE", "GATE.IO", "BINGX", "COINBASE", "KRAKEN", "BITFINEX",
    "HTX", "HTX_FUTURES", "BITMEX", "DERIBIT", "EXNESS", "HUOBI", "HUOBI.PRO",
    "HUOBIPRO", "POLONIEX", "CRYPTOCOM", "BITVAVO", "EXMO", "BITMART", "HITBTC",
    "PROBIT", "BITUNIX", "COINEX",
)
_KNOWN_EXCHANGE_PATTERN = "|".join(sorted(set(_KNOWN_EXCHANGES), key=len, reverse=True))
_EXCHANGE_PLACEHOLDERS = {
    "ALL", "ANY", "FUTURE", "FUTURES", "SPOT", "PERP", "PERPETUAL", "ENTRY",
    "TARGET", "TARGETS", "STOP", "SL", "TP", "LONG", "SHORT", "BUY", "SELL",
    "NONE", "NA", "N/A", "UNKNOWN", "MULTIPLE", "VARIOUS", "GLOBAL",
    "ALL_EXCHANGES", "ANY_EXCHANGE", "ALLEXCHANGES", "ANYEXCHANGE",
}
_EXCHANGE_LABEL_RE = re.compile(
    r"(?i)\b(?:exchanges?|venue|platform|صرافی)[ \t]*[:：\-][ \t]*([A-Za-z][A-Za-z0-9_.-]{1,20})"
)
_EXCHANGE_AFTER_PREP_RE = re.compile(
    r"(?i)\b(?:on|via|at)[ \t]+#?[ \t]*(" + _KNOWN_EXCHANGE_PATTERN + r")\b"
)
_EXCHANGE_HASH_RE = re.compile(r"(?i)#(" + _KNOWN_EXCHANGE_PATTERN + r")\b")
_EXCHANGE_WITH_MARKET_RE = re.compile(
    r"(?i)\b(" + _KNOWN_EXCHANGE_PATTERN + r")[ \t]+(?:futures?|spot|perp(?:etual)?)\b"
)
_PERP_RE = re.compile(r"(?i)\b(?:perpetual(?:\s+futures?)?|perp(?:etual)?|perps)\b")
_FUTURES_RE = re.compile(r"(?i)\b(?:futures?|futures\s+contract)\b")
_SPOT_RE = re.compile(r"(?i)\b(?:spot)\b")
_CONDITION_MARKERS_RE = re.compile(
    r"(?i)(?:\b(?:if|after|only\s+if|once|when|unless|until|breakout|break\s+out|"
    r"retest|re-test|confirm(?:ation|ed)?|candle\s+close|on\s+close|"
    r"close\s+(?:above|below)|closes?\s+(?:above|below)|pending|buy\s+stop|"
    r"sell\s+stop|stop\s+order|limit\s+order|close|کلوز|کندل)\b|"
    r"در\s*صورت|اگر|وقتی|بعد\s*از|تثبیت|شکست|پولبک|ری\s*تست|بسته\s*شدن|"
    r"в\s*случае|если|после|при\s+подтверждении|пробой|ретест|закрытие)"
)
_AMBIGUOUS_COMMA_RE = re.compile(r"(?<![\d.])\d+,\d+")
_SCALP_TRADE_RE = re.compile(r"(?im)^[^\w\n]*SCALP\s+TRADE\s*[-–—]\s*([A-Za-z0-9]{2,15})\b")
_TAG_RE = re.compile(r"(?<![A-Za-z0-9])[#$]([A-Za-z0-9]{2,15})(?:USDT)?\b")
_BEFORE_SIDE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])([A-Za-z0-9]{2,15})\s*(?:[-–—:]|\s)\s*"
    r"(?:long|short|buy|sell)\b"
)
_TITLE_SYMBOL_SIDE_RE = re.compile(
    r"(?im)^[^\w\n]*([A-Za-z][A-Za-z0-9]{1,14})[ \t]+(?:long|short|buy|sell)[ \t]*$"
)
_TP_DOT_LINE_RE = re.compile(r"(?im)^[ \t]*tp\.?[ \t]*$")
_TP_DOT_STOP_RE = re.compile(r"(?im)^[ \t]*stop[ \t]*$")
_BULLET_NUMBER_LINE_RE = re.compile(r"^(?:[^\w\s]+\s*)?(\d+(?:\.\d+)?)$")
_BULLET_GROUPED_NUMBER_LINE_RE = re.compile(
    r"^(?:[^\w\s]+\s*)?(\d{1,3}(?:\.\d{3})+\.\d{1,2})$"
)
_PERSIAN_SELL_LINE_RE = re.compile(r"(?im)^[ \t]*سل[ \t]*$")
_LEVERAGE_RE = re.compile(
    r"(?i)(?:leverage|lev|اهرم|плечо)\s*[:\-]?\s*[^\n]{0,30}?"
    r"(\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?\s*[xX×Х])"
)
_LEVERAGE_FALLBACK_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?\s*[xX×Х])(?![A-Za-z0-9])"
)

_ENTRY_ALLOWED_WORDS = {
    "to", "or", "and", "at", "now", "market", "entry", "limit", "approx", "around",
    "range", "zone", "price", "buy", "sell", "long", "short", "set", "order",
    "martingale", "with", "the", "on", "by", "via", "ref", "reference",
    "cmp", "till",
    "تا", "یا", "با", "بازار", "ورود", "قیمت", "محدوده", "حوالی", "تقریبا",
    "по", "рынку", "на", "и", "вход", "цена",
}
_SECOND_ENTRY_RE = re.compile(r"(?i)\b(?:2nd|second)\s+entry\s*[:：=\-]?\s*")
_ENTRY_LIST_START_RE = re.compile(
    r"(?i)(?:\b(?:entry|entries)(?:[ \t]*(?:price|zone|point))?|"
    r"نقاط\s*ورود|نقطه\s*ورود|محدوده\s*ورود|ورود)"
    r"\s*[:：]?\s*(?:\n[ \t]*)*1\s*\)"
)
_LIST_MARKER_RE = re.compile(r"(?<![\d.])\d{1,3}\s*\)")
_UPDATE_PHRASE_RE = re.compile(
    r"(?i)\btrade\s+update\b|آپدیت|"
    r"(?:نقطه|نقاط|محدوده)\s*(?:ورود)?[^.\n]{0,25}فعال\s*شد|"
    r"ورود\s+(?:اول|دوم|سوم|چهارم|\d+)\s+(?:فعال|انجام|پر)\s*شد|"
    r"\bمیانگین\b[^.\n]{0,40}شده|ورود\s+جدید|اهداف\s+جدید|"
    r"هنوز\s*Pending|"
    r"\bnew\s+(?:sl|stop(?:\s*loss)?|tp|target)\b|"
    r"\bentered\s+entry\s+zone\b|\baverage\s+entry\s+price\b|"
    r"\ball\s+entry\s+targets?\s+(?:achieved|filled)\b"
)
_STOP_MANAGEMENT_RE = re.compile(
    r"(?i)(?:"
    r"(?:after|once|when)\s+(?:the\s+)?(?:first\s+)?"
    r"(?:take[\s\-]*profit|tp\s*1?|target\s*1?)[^.\n]{0,80}"
    r"(?:move|shift|set|trail)[^.\n]{0,40}(?:stop|sl)|"
    r"move\s+(?:the\s+|your\s+)?stop(?:\s*loss)?\s+to\s+"
    r"(?:entry|your\s+entry|actual\s+entry|breakeven|break[\s\-]*even|be)\b|"
    r"\bsl\s+(?:to\s+)?(?:be|breakeven|break[\s\-]*even|entry)\b|"
    r"trail(?:ing)?\s+stop|"
    r"после\s+первой\s+цели[^.\n]{0,120}(?:стоп|без\s+убытк|безубыт)|"
    r"стоп\s+в\s+без\s+убытк|"
    r"بعد\s+از\s+(?:اولین|اول|نخستین)\s+(?:هدف|تارگت)[^.\n]{0,80}"
    r"(?:حد\s*ضرر|استاپ)[^.\n]{0,60}(?:سربه|سر\s*به|ورود|بدون\s*ضرر)"
    r")"
)
_CONDITION_RE = re.compile(
    r"(?i)(\(?\s*(?:or|if|after|only\s+if|once|when|در\s*صورت|اگر|وقتی|بعد\s*از|в\s*случае|если)\b[^)\n]{0,100})"
)


def _collapse(text: str | None, limit: int = 180) -> str | None:
    if not text:
        return None
    cleaned = re.sub(r"\s+", " ", text).strip(" -–—:|,،")
    if not cleaned:
        return None
    return cleaned[:limit]


def _has_negative_sign(text: str, start: int) -> bool:
    """True for an attached negative literal such as '-100' or '= -100'."""
    if start == 0 or text[start - 1] != "-":
        return False
    if start == 1:
        return True
    immediate_before = text[start - 2]
    before_index = start - 2
    while before_index >= 0 and text[before_index].isspace():
        before_index -= 1
    if before_index < 0:
        return True
    before = text[before_index]
    # A hyphen after a previous value ("53 -57" or "1.2 -0.8") is a list/range
    # separator, not a negative sign.
    if before.isdigit() or before in ")]":
        return False
    return immediate_before.isspace() or immediate_before in ":：=([{\n\t"


def _numbers_from(
    text: str,
    *,
    allow_percent: bool = False,
    strip_markers: bool = True,
) -> list[float]:
    seg = text
    if strip_markers:
        seg = re.sub(r"(?i)\b(?:entry|вход|ورود)\s*#?\d+\b", " ", seg)
        seg = re.sub(r"(?i)\b(?:tp|target|take\s*profit|stop\s*loss|sl)\s*\d+\b", " ", seg)
        seg = re.sub(r"(?i)\b(?:t[еe]йк\w*|цел\w*)\s*\d+\b", " ", seg)
        seg = re.sub(
            r"(?<![\d.])\d{1,2}\s*[:：]\s*\d{2}(?:\s*[:：]\s*\d{2})?(?![\d.])",
            " ", seg,
        )
        seg = re.sub(r"(?<![\d.])\d{1,2}\s*[:：]\s*", " ", seg)
        seg = re.sub(r"(?<![\d.])\d{1,2}\s*\)\s*", " ", seg)
        seg = re.sub(r"(?i)\b(?:tp|target|take\s*profit|stop\s*loss|sl)\s*[:：=\-]?\s*", " ", seg)
        seg = re.sub(r"(?i)\b(?:t[еe]йк\w*|цел\w*)\s*[:：=\-]?\s*", " ", seg)
    values: list[float] = []
    for m in _NUMBER_RE.finditer(seg):
        raw = m.group(1)
        if _has_negative_sign(seg, m.start()):
            continue
        tail = seg[m.end():m.end() + 12].lstrip()
        if tail.startswith(("%", "٪")):
            if allow_percent:
                values.append(float(raw))
            continue
        if tail[:1] in {"x", "X", "×", "Х", "х"}:
            continue
        if re.match(r"(?i)^(?:percent\b|درصد)", tail):
            continue
        value = float(raw)
        if not math.isfinite(value) or value <= 0:
            continue
        values.append(value)
    return values


def _unique(values: list[float]) -> list[float]:
    seen: set[float] = set()
    out: list[float] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _segment(text: str, start: int, end_re: re.Pattern[str], limit: int) -> str:
    tail = text[start:start + limit]
    match = end_re.search(tail)
    if match:
        return tail[:match.start()]
    end = start + len(tail)
    if end < len(text) and tail and (
        tail[-1].isdigit() or tail[-1] in ".,"
    ) and (text[end].isdigit() or text[end] in ".,"):
        cut = len(tail)
        while cut > 0 and (tail[cut - 1].isdigit() or tail[cut - 1] in ".,"):
            cut -= 1
        tail = tail[:cut]
    return tail


def _trim_entry_segment(segment: str) -> tuple[str, bool]:
    tokens = re.findall(r"\S+", segment)
    kept: list[str] = []
    saw_number = False
    for token in tokens:
        words = re.findall(r"[A-Za-zА-Яа-яЁёÀ-ÿ]+", token)
        if words:
            if any(word.lower() not in _ENTRY_ALLOWED_WORDS for word in words):
                break
        kept.append(token)
        if any(ch.isdigit() for ch in token):
            saw_number = True
        if saw_number and token.endswith((".", "!", "?")):
            break
    return " ".join(kept), saw_number


_STABLE_BASES = {"USDT", "USDC", "USD", "BUSD", "DAI", "FDUSD", "TUSD"}


def _clean_symbol(
    raw: str,
    *,
    allow_phrase_words: bool = False,
    allow_numeric: bool = False,
) -> str | None:
    sym = raw.upper()
    if sym.endswith("USDT") and len(sym) > 4:
        sym = sym[:-4]
    if not sym or (sym.isdigit() and not allow_numeric) or sym in _STABLE_BASES:
        return None
    if sym in _HARD_SYMBOL_BLACKLIST:
        return None
    if not allow_phrase_words and sym in _SYMBOL_BLACKLIST:
        return None
    return sym


def _classify_asset(base: str, quote: str | None) -> str | None:
    if base in _METAL_CODES:
        return "METAL"
    if base in _COMMODITY_CODES:
        return "COMMODITY"
    if base in _FIAT_CODES and (quote is None or quote in _FIAT_CODES):
        return "FOREX"
    if quote is not None:
        return "CRYPTO"
    return None


def _extract_market_type(text: str) -> str | None:
    perp = bool(_PERP_RE.search(text))
    futures = bool(_FUTURES_RE.search(text) or re.search(
        r"(?:بازار|مارکت|نوع\s*سیگنال|نوع\s*معامله)[ \t]*[:：]?[ \t]*فیوچرز|"
        r"(?<![\u0600-\u06FF])фьючерс(?:ы|ов)?(?![\u0600-\u06FF])",
        text, re.I,
    ))
    spot = bool(_SPOT_RE.search(text) or re.search(
        r"(?:بازار|مارکت|نوع\s*سیگنال|نوع\s*معامله)[ \t]*[:：]?[ \t]*اسپات",
        text, re.I,
    ))
    if spot and (perp or futures):
        return None
    if perp:
        return "PERPETUAL"
    if futures:
        return "FUTURES"
    if spot:
        return "SPOT"
    return None


def _clean_exchange(value: str) -> str | None:
    token = value.upper().strip("._-,:：")
    if not token or token in _EXCHANGE_PLACEHOLDERS:
        return None
    return token


def _extract_exchange(text: str) -> str | None:
    match = _EXCHANGE_LABEL_RE.search(text)
    if match:
        cleaned = _clean_exchange(match.group(1))
        if cleaned:
            return cleaned
    for pattern in (_EXCHANGE_WITH_MARKET_RE, _EXCHANGE_AFTER_PREP_RE, _EXCHANGE_HASH_RE):
        match = pattern.search(text)
        if match:
            cleaned = _clean_exchange(match.group(1))
            if cleaned:
                return cleaned
    return None


# Suffixes safe to split without a separator; avoid common-word endings such
# as TRY ("Entry") and short fiat codes that collide with prose.
_QUOTE_SUFFIXES = tuple(sorted({
    "USDT", "USDC", "BUSD", "FDUSD", "TUSD", "USDE", "USDQ", "XUSD", "USD1",
    "DAI", "USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CHF", "NZD", "CNY",
    "INR", "BRL", "PLN", "BTC", "ETH", "BNB", "SOL", "MNT",
}, key=len, reverse=True))


def _valid_explicit_quote(quote: str) -> bool:
    q = quote.upper()
    if not re.fullmatch(r"[A-Z0-9]{2,8}", q) or not any(ch.isalpha() for ch in q):
        return False
    if q in _HARD_SYMBOL_BLACKLIST or q in {"PAIR", "PAIRS", "MARKET", "TYPE", "SPOT", "FUTURES"}:
        return False
    if q not in _QUOTE_CODES and not q.isalpha():
        return False
    return quote.isupper() or q in _QUOTE_CODES


def _split_concat_quote(raw: str) -> tuple[str, str] | None:
    token = raw.upper()
    if token in _STABLE_BASES or token in _QUOTE_CODES:
        return None
    for suffix in _QUOTE_SUFFIXES:
        if len(token) > len(suffix) and token.endswith(suffix):
            base = token[:-len(suffix)]
            if base:
                return base, suffix
    return None


def _quote_for_base(text: str, base: str) -> str | None:
    for match in _PAIR_RE.finditer(text):
        if match.group("base").upper() == base:
            quote = match.group("quote")
            if _valid_explicit_quote(quote):
                return quote.upper()
    for match in _ALIAS_PAIR_RE.finditer(text):
        if match.group(2).upper() == base:
            return match.group(3).upper()
    spaced = re.search(
        r"(?i)(?<![A-Za-z0-9])[#$]?\s*" + re.escape(base)
        + r"\s+(?:[#$])?(" + _QUOTE_PATTERN + r")\b(?![A-Za-z0-9_])",
        text,
    )
    if spaced:
        return spaced.group(1).upper()
    return None


def _build_instrument(
    text: str,
    raw_base: str,
    raw_quote: str | None = None,
    *,
    allow_phrase_words: bool = False,
    allow_numeric: bool = False,
) -> dict[str, str | None] | None:
    raw = raw_base.upper()
    quote = raw_quote.upper() if raw_quote else None
    if quote is not None and not _valid_explicit_quote(quote):
        quote = None
    if quote is None:
        split = _split_concat_quote(raw)
        if split:
            raw, quote = split
    if raw == "USD" and quote in _FIAT_CODES:
        base = "USD"
    else:
        base = _clean_symbol(
            raw, allow_phrase_words=allow_phrase_words, allow_numeric=allow_numeric
        )
    if not base:
        return None
    if quote is None:
        quote = _quote_for_base(text, base)
    return {
        "symbol": base,
        "base_asset": base,
        "quote_asset": quote,
        "market_type": _extract_market_type(text),
        "asset_class": _classify_asset(base, quote),
        "exchange": _extract_exchange(text),
    }


def _extract_instrument(text: str) -> dict[str, str | None] | None:
    # A few channels put the ticker after a label ("SCALP TRADE - ETH") or
    # after a parenthesized alias ("SILVER (XAG)/USDT"). These are explicit
    # signatures, so only match them when the marker is present.
    scalp = _SCALP_TRADE_RE.search(text)
    if scalp:
        inst = _build_instrument(text, scalp.group(1), allow_phrase_words=True)
        if inst:
            return inst
    alias = _ALIAS_PAIR_RE.search(text)
    if alias:
        inst = _build_instrument(text, alias.group(2), alias.group(3), allow_phrase_words=True)
        if inst:
            return inst
    # An explicit BASE/QUOTE pair is the strongest evidence, so a coin whose
    # name is also an English word (for example POWER/USDT) is kept here.
    for match in _PAIR_RE.finditer(text):
        base = match.group("base")
        quote = match.group("quote")
        if not _valid_explicit_quote(quote):
            continue
        if len(base) == 1 and not base.isupper() and not base.isdigit():
            continue
        inst = _build_instrument(
            text, base, quote, allow_phrase_words=True, allow_numeric=True
        )
        if inst:
            return inst
    fiat = _FIAT_PAIR_RE.search(text)
    if fiat and fiat.group(1).upper() in _FIAT_CODES and fiat.group(2).upper() in _FIAT_CODES:
        inst = _build_instrument(text, fiat.group(1), fiat.group(2), allow_phrase_words=True)
        if inst:
            return inst
    explicit = _EXPLICIT_SYMBOL_RE.search(text)
    if explicit:
        inst = _build_instrument(
            text, explicit.group(1), explicit.group(2),
            allow_phrase_words=True, allow_numeric=True,
        )
        if inst:
            return inst
    for match in _CONCAT_TOKEN_RE.finditer(text):
        token = match.group(1)
        if match.start() > 0 and text[match.start() - 1] in "=/&%?.:_\\":
            continue
        if not (token.isupper() or token[:1].isupper()):
            continue
        if _split_concat_quote(token) is None:
            continue
        inst = _build_instrument(text, token, allow_numeric=True)
        if inst:
            return inst
    for match in _TAG_RE.finditer(text):
        inst = _build_instrument(text, match.group(1))
        if inst:
            return inst
    title = _TITLE_SYMBOL_SIDE_RE.search(text)
    if title and (
        _ENTRY_LABEL_RE.search(text)
        or _STOP_LABEL_RE.search(text)
        or _TARGET_LABEL_RE.search(text)
    ):
        inst = _build_instrument(text, title.group(1))
        if inst:
            return inst
    for match in _BEFORE_SIDE_RE.finditer(text):
        raw_base = match.group(1)
        # In running prose ("this short setup") lowercase words are not tickers.
        if not raw_base.isupper() or not any(ch.isalnum() for ch in raw_base):
            continue
        # Do not treat timeframe tokens such as 4H or 1D as symbols.
        if re.fullmatch(r"\d{1,2}[HhDdMmWw]", raw_base):
            continue
        inst = _build_instrument(text, raw_base)
        if inst:
            return inst
    return None


def _extract_symbol(text: str) -> str | None:
    instrument = _extract_instrument(text)
    return str(instrument["symbol"]) if instrument else None


def _direction_word(value: str) -> str | None:
    low = value.lower()
    if low in {"long", "buy", "لانگ", "خرید", "лонг", "покупка"}:
        return "LONG"
    if low in {"short", "sell", "شورت", "فروش", "шорт", "продажа"}:
        return "SHORT"
    return None


def _extract_side(text: str) -> str | None:
    cleaned = re.sub(r"(?i)\b(?:short|long)[\s\-]?term\b", " ", text)
    priority = _SIDE_PRIORITY_RE.search(cleaned)
    if priority:
        side = _direction_word(priority.group(1).strip().split()[0]) if priority.group(1).strip() else None
        if side:
            return side
        token = _SIDE_TOKEN_RE.search(priority.group(1))
        if token:
            side = _direction_word(token.group(0))
            if side:
                return side
    pair = _SIDE_PAIR_RE.search(cleaned)
    if pair:
        word = next(g for g in pair.groups() if g)
        side = _direction_word(word)
        if side:
            return side
    if _PERSIAN_SELL_LINE_RE.search(cleaned):
        return "SHORT"
    counts = Counter()
    first_side: str | None = None
    for match in _SIDE_TOKEN_RE.finditer(cleaned):
        side = _direction_word(match.group(0))
        if side:
            counts[side] += 1
            if first_side is None:
                first_side = side
    if len(counts) == 1:
        return first_side
    if first_side:
        return first_side
    if re.search(r"(?i)\b(?:buying|buy)\s+setup\b", cleaned):
        return "LONG"
    if re.search(r"(?i)\b(?:selling|sell)\s+setup\b", cleaned):
        return "SHORT"
    return None


_NUMBERED_ENTRY_RE = re.compile(
    r"(?i)(?:(?:entry|точка\s*входа|вход)\s*#?\d+(?![\d.])"
    r"|(?:نقاط\s*ورود|نقطه\s*ورود|محدوده\s*ورود|ورود|پله)\s*(?:#?\d+(?![\d.])|اول|دوم|سوم|چهارم))"
    r"\s*[:：=\-]?[ \t]*"
)


def _space_number_after_persian(segment: str) -> str:
    return re.sub(r"(?<=[\u0600-\u06FF])(?=\d)", " ", segment)


def _numbered_entries(text: str) -> list[float]:
    """Collect prices from labelled staged entries such as Entry 1 / Entry 2."""
    values: list[float] = []
    for m in _NUMBERED_ENTRY_RE.finditer(text):
        line_end = text.find("\n", m.end())
        if line_end == -1:
            line_end = len(text)
        segment = text[m.end():line_end]
        if not segment.strip():
            pos = line_end + 1
            while pos < len(text):
                next_end = text.find("\n", pos)
                if next_end == -1:
                    next_end = len(text)
                candidate = text[pos:next_end]
                if candidate.strip():
                    if not (_ENTRY_LABEL_RE.match(candidate.strip())
                            or _NUMBERED_ENTRY_RE.match(candidate.strip())):
                        segment = candidate
                    break
                pos = next_end + 1
        trimmed, saw_number = _trim_entry_segment(segment)
        if saw_number:
            values.extend(_numbers_from(_space_number_after_persian(trimmed)))
    return _unique(values)


def _second_entries(text: str) -> list[float]:
    values: list[float] = []
    for m in _SECOND_ENTRY_RE.finditer(text):
        line_end = text.find("\n", m.end())
        seg = text[m.end():line_end if line_end != -1 else m.end() + 80]
        trimmed, _ = _trim_entry_segment(seg)
        values.extend(_numbers_from(trimmed))
    return _unique(values)


def _numbered_list_entries(text: str) -> list[float]:
    """Collect a block of numbered entries such as Entry: 1) 0.18 2) 0.17."""
    start = _ENTRY_LIST_START_RE.search(text)
    if not start:
        return []
    marker_start = text.rfind("1)", start.start(), start.end())
    if marker_start == -1:
        return []
    pos = text.rfind("\n", 0, marker_start) + 1
    values: list[float] = []
    while pos < len(text):
        line_end = text.find("\n", pos)
        if line_end == -1:
            line_end = len(text)
        line = text[pos:line_end]
        if not line.strip():
            break
        markers = list(_LIST_MARKER_RE.finditer(line))
        if not markers or line[:markers[0].start()].strip():
            break
        for idx, marker in enumerate(markers):
            seg_end = markers[idx + 1].start() if idx + 1 < len(markers) else len(line)
            seg = line[marker.end():seg_end]
            trimmed, _ = _trim_entry_segment(seg)
            values.extend(_numbers_from(trimmed))
        pos = line_end + 1
    return _unique(values)


_ENTRY_TARGETS_RE = re.compile(r"(?i)\bentry\s*targets?\s*[:：]?\s*")
_ENTRY_SECTION_END_RE = re.compile(
    r"(?i)(?:take[\s\-]*profits?|profit\s*targets?|targets?|stop[\s\-]*loss|stoploss|"
    r"\bstop\b|\bsl\b|leverage|lev\b|margin|risk|@[A-Za-z0-9_]{3,}|"
    r"📌|⚠️|⛔|🛑|🔴|➖{3,}|={3,})"
)


def _has_condition_marker(text: str) -> bool:
    return bool(_CONDITION_MARKERS_RE.search(text))


def _entry_has_condition(text: str) -> bool:
    match = _ENTRY_LABEL_RE.search(text) or _DIRECT_ENTRY_RE.search(text)
    if match is None:
        return False
    tail = text[match.end():match.end() + 260]
    for end_re in (_STOP_LABEL_RE, _TARGET_LABEL_RE, _TAKE_PROFIT_LABEL_RE):
        end_match = end_re.search(tail)
        if end_match:
            tail = tail[:end_match.start()]
    return _has_condition_marker(tail)


def _continuation_entry_values(text: str, end_index: int) -> list[float]:
    """Collect bare price lines immediately after an entry line."""
    if end_index >= len(text) or text[end_index] != "\n":
        return []
    pos = end_index + 1
    values: list[float] = []
    while pos < len(text):
        line_end = text.find("\n", pos)
        if line_end == -1:
            line_end = len(text)
        line = text[pos:line_end].strip()
        if not line:
            break
        match = re.fullmatch(r"(?:[-•·*]\s*)?(\d+(?:\.\d+)?)", line)
        if not match:
            break
        values.append(float(match.group(1)))
        pos = line_end + 1
    return values


def _extract_entry(
    text: str,
) -> tuple[tuple[str, list[float], str | None] | None, str | None]:
    if _entry_has_condition(text):
        return None, "conditional_entry_unsupported"
    entry_targets = _ENTRY_TARGETS_RE.search(text)
    if entry_targets:
        raw_seg = _segment(text, entry_targets.end(), _ENTRY_SECTION_END_RE, 300)
        values = _unique(_numbers_from(raw_seg))
        if values:
            entry_type = "STAGED" if len(values) > 1 else "LIMIT"
            return (entry_type, values, None), None
    list_entries = _numbered_list_entries(text)
    if list_entries:
        entry_type = "STAGED" if len(list_entries) > 1 else "LIMIT"
        return (entry_type, list_entries, None), None
    labelled_entries = _numbered_entries(text)
    if len(labelled_entries) >= 2:
        return ("STAGED", labelled_entries, None), None
    match = _ENTRY_LABEL_RE.search(text)
    if not match:
        match = _DIRECT_ENTRY_RE.search(text)
    if not match:
        return None, "entry"
    raw_seg = _segment(text, match.end(), _ENTRY_END_RE, 240)
    trimmed, _ = _trim_entry_segment(raw_seg)
    has_market = bool(re.search(
        r"(?i)по\s*рынку|\bmarket\b|market\s*price|\binstant\b|قیمت\s*بازار|بازار",
        raw_seg,
    ))
    entries = _unique(_numbers_from(trimmed))
    if not entries and not has_market:
        # Formats such as "Entry: Short EntryPrice: 0.4793" repeat the label;
        # use the first label that actually carries a price.
        for alt in _ENTRY_LABEL_RE.finditer(text, match.end()):
            alt_raw = _segment(text, alt.end(), _ENTRY_END_RE, 240)
            alt_trimmed, _ = _trim_entry_segment(alt_raw)
            alt_entries = _unique(_numbers_from(alt_trimmed))
            if alt_entries:
                match, raw_seg, trimmed = alt, alt_raw, alt_trimmed
                entries = alt_entries
                has_market = bool(re.search(
                    r"(?i)по\s*рынку|\bmarket\b|market\s*price|\binstant\b|قیمت\s*بازار|بازار",
                    raw_seg,
                ))
                break
    continuation = _continuation_entry_values(text, match.end() + len(raw_seg))
    if continuation:
        entries = _unique([*entries, *continuation])
    second = _second_entries(text)
    if second:
        entries = _unique([*entries, *second])
    if has_market:
        if re.search(r"(?i)\bmarket\b", raw_seg):
            note = "market"
        elif re.search(r"(?i)по\s*рынку", raw_seg):
            note = "по рынку"
        else:
            note = "market"
        return ("MARKET", entries, note), None
    if not entries:
        return None, "entry"
    if len(entries) == 1:
        entry_type = "LIMIT"
    elif second or re.search(r"(?i)2nd\s+entry|entry\s*(?:#?\d+)|(?:^|\s)\d+\s*\)", raw_seg):
        entry_type = "STAGED"
    elif re.search(r"(?i)\d\s*(?:-|to|تا)\s*\d", raw_seg):
        entry_type = "ZONE"
    else:
        entry_type = "STAGED"
    return (entry_type, entries, None), None


def _bullet_line_value(line: str) -> float | None:
    stripped = line.strip()
    match = _BULLET_NUMBER_LINE_RE.match(stripped)
    if match:
        value = float(match.group(1))
        return value if math.isfinite(value) else None
    # The same channel sometimes writes BTC-sized prices with dots as
    # thousands separators, for example 46.683.1. Only accept the
    # unambiguous digit grouping pattern here.
    grouped = _BULLET_GROUPED_NUMBER_LINE_RE.match(stripped)
    if grouped:
        head, decimals = grouped.group(1).rsplit(".", 1)
        value = float(head.replace(".", "") + "." + decimals)
        return value if math.isfinite(value) else None
    return None


def _tp_dot_format_fields(
    text: str,
) -> tuple[str | None, list[float], list[float], float | None] | None:
    """Parse the emoji-bullet Persian template with standalone Tp. and STOP lines.

    This layout is authored by one channel; the markers are required so the
    rule cannot touch prose or other channel layouts.
    """
    tp_match = _TP_DOT_LINE_RE.search(text)
    stop_match = _TP_DOT_STOP_RE.search(text)
    if not tp_match or not stop_match or stop_match.start() <= tp_match.start():
        return None
    prefix = text[:tp_match.start()]
    tag = _TAG_RE.search(prefix) or _TAG_RE.search(text)
    symbol = _clean_symbol(tag.group(1), allow_phrase_words=True) if tag else None
    entries: list[float] = []
    for line in prefix.splitlines():
        value = _bullet_line_value(line)
        if value is not None and value > 0:
            entries.append(value)
    targets: list[float] = []
    for line in text[tp_match.end():stop_match.start()].splitlines():
        value = _bullet_line_value(line)
        if value is not None and value > 0:
            targets.append(value)
    stop_value: float | None = None
    for line in text[stop_match.end():].splitlines():
        value = _bullet_line_value(line)
        if value is not None and value > 0:
            stop_value = value
            break
    return symbol, _unique(entries), _unique(targets), stop_value


def _extract_stop(
    text: str,
) -> tuple[tuple[float, str | None, tuple[float, ...]] | None, str | None]:
    values: list[float] = []
    first_note: str | None = None
    for match in _STOP_LABEL_RE.finditer(text):
        raw_seg = _space_number_after_persian(_segment(text, match.end(), _STOP_END_RE, 140))
        if _has_condition_marker(raw_seg):
            return None, "conditional_stop_loss_unsupported"
        for m in _NUMBER_RE.finditer(raw_seg):
            raw = m.group(1)
            if _has_negative_sign(raw_seg, m.start()):
                continue
            # Numbered list prefixes such as "1)" or "2:" are not price levels.
            if len(raw) <= 2 and re.match(r"\s*[\):：]", raw_seg[m.end():]):
                continue
            tail = raw_seg[m.end():m.end() + 12].lstrip()
            if (tail.startswith(("%", "٪")) or tail[:1] in {"x", "X", "×", "Х", "х"}
                    or re.match(r"(?i)^(?:percent\b|درصد)", tail)):
                continue
            value = float(raw)
            if not math.isfinite(value) or value <= 0:
                continue
            if value not in values:
                values.append(value)
            if first_note is None:
                note_text = raw_seg[:m.start()] + " " + raw_seg[m.end():]
                first_note = _collapse(note_text)
            break
    if not values:
        return None, "stop_loss"
    primary = values[0]
    extras = tuple(v for v in values[1:] if v != primary)
    return (primary, first_note, extras), None


_TAKE_PROFIT_LABEL_RE = re.compile(
    r"(?i)(?:take[\s\-]*profit(?:s|\s*targets?)?|profit\s*targets?|"
    r"حد\s*سود|тейк(?:и)?|цел(?:и|ь))\s*(?:(?:\d+)\s*(?=[:：\)\-–(])\s*)?[:：=\-]?\s*"
)


def _extract_targets(text: str) -> tuple[list[Target], str | None, str | None]:
    candidates: list[re.Match[str]] = []
    take_profit = _TAKE_PROFIT_LABEL_RE.search(text)
    if take_profit is not None:
        candidates.append(take_profit)
    for candidate in _TARGET_LABEL_RE.finditer(text):
        prefix = text[max(0, candidate.start() - 8):candidate.start()].lower()
        if prefix.endswith("entry ") or prefix.endswith("stop "):
            continue
        candidates.append(candidate)
        break
    match = min(candidates, key=lambda item: item.start()) if candidates else None
    if match is None:
        # Some channels list targets as emoji bullets without a "target" label.
        bullet_values = _unique([float(v) for v in re.findall(r"⛳\ufe0f?\s*(\d+(?:\.\d+)?)", text)])
        if bullet_values:
            return [Target(value=v, unit="price") for v in bullet_values], None, None
    if match is None:
        return [], None, "targets"
    condition_scope = text[match.end():match.end() + 200]
    line_end = condition_scope.find("\n")
    if line_end != -1:
        condition_scope = condition_scope[:line_end]
    stop_after = _STOP_LABEL_RE.search(condition_scope)
    if stop_after:
        condition_scope = condition_scope[:stop_after.start()]
    if _has_condition_marker(condition_scope):
        return [], None, "conditional_targets_unsupported"
    raw_seg = _segment(text, match.end(), _TARGET_END_RE, 700)
    if _has_condition_marker(raw_seg):
        return [], None, "conditional_targets_unsupported"
    raw_seg = re.sub(r"(?i)\btp\s*list\b", " ", raw_seg)
    # "SET TP2 0.4000" otherwise loses the leading zero to the marker regex.
    raw_seg = re.sub(r"(?i)\bSET\s+(TP\d+)\b\s*", r"\1: ", raw_seg)
    raw_seg = re.sub(r"(?<![\d.])\b[1-9]\b\s+(?=\d)", " ", raw_seg)
    # Remove durations and R-multiples that are commentary, not target levels.
    raw_seg = re.sub(
        r"(?i)\b(?:after|before|in|within|over)\s+\d+(?:\.\d+)?\s*"
        r"(?:hours?|hrs?|h|days?|d|weeks?|w|minutes?|mins?|months?)\b",
        " ",
        raw_seg,
    )
    raw_seg = re.sub(r"(?i)\b\d+(?:\.\d+)?\s*R\b", " ", raw_seg)
    cleaned = _TARGET_MARKERS_RE.sub(" ", raw_seg)
    # A percentage in parentheses right after a price is an annotation of that
    # price target (for example "0.4765 (5.15%)"), not a separate % target.
    target_text = re.sub(r"\(\s*[+-]?\d+(?:\.\d+)?\s*%\s*\)", " ", cleaned)
    prices = _unique(_numbers_from(target_text, allow_percent=False))
    percents = _unique([float(v) for v in _PERCENT_RE.findall(target_text)])
    if prices and percents:
        return [], None, "mixed_target_units"
    if prices:
        return [Target(value=v, unit="price") for v in prices], None, None
    if percents:
        return [Target(value=v, unit="percent") for v in percents], None, None
    note = _collapse(cleaned, limit=140)
    return [], note, "targets"


_INR_AMOUNT_RE = re.compile(r"(?i)\bINR\s*[\d,]+(?:\.\d+)?")
_THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?:\D|$))")
_DUAL_CURRENCY_HINT_RE = re.compile(r"(?:\$|\bUSD\b|\bUSDT\b)", re.IGNORECASE)


def _normalize_currency_duals(text: str) -> str:
    """For dual INR/USD quotes keep USD price levels, which match USDT pairs."""
    if not re.search(r"(?i)\bINR\b", text) or not _DUAL_CURRENCY_HINT_RE.search(text):
        return text
    cleaned = _INR_AMOUNT_RE.sub(" ", text)
    cleaned = cleaned.replace("$", " ")
    while True:
        updated = _THOUSANDS_RE.sub("", cleaned)
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def _extract_leverage(text: str) -> str | None:
    match = _LEVERAGE_RE.search(text) or _LEVERAGE_FALLBACK_RE.search(text)
    if not match:
        return None
    return re.sub(r"\s+", "", match.group(1)).replace("Х", "x").replace("х", "x").lower()


def _is_managed_update(text: str) -> bool:
    if _UPDATE_PHRASE_RE.search(text):
        return True
    entry_labels = len(re.findall(r"(?i)\bentry\s*:", text))
    stop_labels = len(re.findall(r"(?i)\b(?:stop\s*loss|sl)\s*:", text))
    return entry_labels >= 2 and stop_labels >= 2


def _classify_body(text: str) -> str:
    if _is_managed_update(text):
        return "UPDATE_OR_RESULT"
    if re.search(
        r"(?i)(?:"
        r"\b(?:target\s*\d*\s*hit|tp\s*\d*\s*hit|hit\s+(?:tp|target)|"
        r"hit\s+(?:the\s+)?stop|stopped\s+at|hit\s+(?:\d+(?:st|nd|rd|th)?\s+)?target|"
        r"closed\s+(?:in\s+)?(?:profit|loss|breakeven)|stopped\s*out|"
        r"profit\s*(?:update|booked|secured)|secured\s+profits?|"
        r"still\s+holding|entered\s+entry\s+zone|average\s+entry\s+price|"
        r"all\s+entry\s+targets?\s+(?:achieved|filled)|"
        r"all\s+take[\s\-]*profit\s+targets?\s+achieved|"
        r"(?:take[\s\-]*profit|tp\s*\d*|target\s*\d*)\s*(?:✅|✔|☑)?\s*"
        r"(?:hit|reached|achieved|done)|"
        r"profit\s*update|results?)\b"
        r"|(?:(?<!take )(?<!take- )(?<!take\s)profit|update|results?)\s*[:：]"
        r"|آپدیت\s+معامله|حد\s*سود[^.\n]{0,30}(?:فعال|زد|رسید|محقق)|"
        r"تارگت[^.\n]{0,30}(?:فعال|زد|رسید|محقق)|"
        r"هدف\s*سود[^.\n]{0,30}(?:فعال|زد|رسید|محقق)|"
        r"محقق\s+شد|سیو\s+سود|سود\s+خالص|"
        r"тейк\w*\s*(?:достигнут|выполнен)|профит\s*[:：]|"
        r"прибыль\s*[:：]|забрали\s+все\s+цели|зафиксировал|по\s+вчерашнему\s+сигналу"
        r")",
        text,
    ):
        return "UPDATE_OR_RESULT"
    if re.search(
        r"(?i)(join\s+(?:vip|premium)|premium\s+channel|vip\s+signal|"
        r"برای\s*ورود\s*به\s*vip|لینک\s*ثبت\s*نام|register|registration|sign\s*up)",
        text,
    ):
        return "PROMO"
    return "SIGNAL"


_CONTRADICTION_WARNINGS = {
    "stop_not_below_long_entry",
    "stop_not_above_short_entry",
    "target_not_above_long_entry",
    "target_not_below_short_entry",
    "extra_stop_not_below_long_entry",
    "extra_stop_not_above_short_entry",
    "target_not_above_stop_long",
    "target_not_below_stop_short",
}


def _validate(signal: ExtractedSignal) -> tuple[list[str], float]:
    warnings: list[str] = []
    confidence = 1.0
    price_targets = [t.value for t in signal.targets if t.unit == "price"]
    if signal.entry_type == "MARKET" and not signal.entries:
        confidence -= 0.1
        warnings.append("market_entry_without_reference_price")
    if signal.targets and all(t.unit == "percent" for t in signal.targets):
        confidence -= 0.1
        warnings.append("percentage_targets_only")
    if signal.entries:
        entry_low, entry_high = min(signal.entries), max(signal.entries)
        if signal.side == "LONG":
            if signal.stop_loss >= entry_low:
                confidence -= 0.3
                warnings.append("stop_not_below_long_entry")
            if any(stop >= entry_low for stop in signal.extra_stops):
                confidence -= 0.3
                warnings.append("extra_stop_not_below_long_entry")
            if any(t <= entry_high for t in price_targets):
                confidence -= 0.25
                warnings.append("target_not_above_long_entry")
        else:
            if signal.stop_loss <= entry_high:
                confidence -= 0.3
                warnings.append("stop_not_above_short_entry")
            if any(stop <= entry_high for stop in signal.extra_stops):
                confidence -= 0.3
                warnings.append("extra_stop_not_above_short_entry")
            if any(t >= entry_low for t in price_targets):
                confidence -= 0.25
                warnings.append("target_not_below_short_entry")
    elif price_targets:
        if signal.side == "LONG" and any(t <= signal.stop_loss for t in price_targets):
            confidence -= 0.3
            warnings.append("target_not_above_stop_long")
        if signal.side == "SHORT" and any(t >= signal.stop_loss for t in price_targets):
            confidence -= 0.3
            warnings.append("target_not_below_stop_short")
    return warnings, max(0.0, round(confidence, 2))


def _looks_signal_like(text: str) -> bool:
    return bool(
        _PAIR_RE.search(text)
        or _ALIAS_PAIR_RE.search(text)
        or _EXPLICIT_SYMBOL_RE.search(text)
        or _TAG_RE.search(text)
        or _SIDE_TOKEN_RE.search(text)
        or _ENTRY_LABEL_RE.search(text)
        or _STOP_LABEL_RE.search(text)
        or _TARGET_LABEL_RE.search(text)
        or _TAKE_PROFIT_LABEL_RE.search(text)
    )


def parse_signal(text: str) -> ParseResult:
    """Parse one message and return a valid signal or a clear rejection reason.

    A complete signal needs an instrument, direction, an entry (price or an
    explicit market entry), a numeric stop loss and at least one numeric or
    percentage target. Conditional or contradictory instructions are rejected
    rather than guessed.
    """
    normalized = _normalize_currency_duals(normalize_text(text))
    if not normalized:
        return ParseResult("NON_SIGNAL", None, ("empty_message",))

    if _is_managed_update(normalized):
        return ParseResult("NON_SIGNAL", None, ("update_post",))
    body_type = _classify_body(normalized)
    if body_type == "UPDATE_OR_RESULT":
        return ParseResult("NON_SIGNAL", None, ("update_or_result",))
    is_promo = body_type == "PROMO"
    if _AMBIGUOUS_COMMA_RE.search(normalized) and _looks_signal_like(normalized):
        if is_promo:
            return ParseResult("NON_SIGNAL", None, ("promo",))
        return ParseResult("INCOMPLETE", None, ("ambiguous_decimal_comma",))

    instrument = _extract_instrument(normalized)
    side = _extract_side(normalized)
    entry, entry_reason = _extract_entry(normalized)
    stop, stop_reason = _extract_stop(normalized)
    targets, target_note, target_reason = _extract_targets(normalized)
    tp_dot = _tp_dot_format_fields(normalized)
    if tp_dot is not None:
        dot_symbol, dot_entries, dot_targets, dot_stop = tp_dot
        if dot_symbol:
            instrument = (
                _build_instrument(normalized, dot_symbol, allow_phrase_words=True) or instrument
            )
        if dot_entries:
            entry = ("STAGED" if len(dot_entries) > 1 else "LIMIT", dot_entries, None)
            entry_reason = None
        else:
            entry = None
            entry_reason = "entry"
        if dot_stop is not None:
            stop = (dot_stop, None, ())
            stop_reason = None
        else:
            stop = None
            stop_reason = "stop_loss"
        if dot_targets:
            targets = [Target(value=value, unit="price") for value in dot_targets]
            target_note = None
            target_reason = None
        else:
            targets = []
            target_note = None
            target_reason = "targets"
    leverage = _extract_leverage(normalized)

    inferred_side = False
    if not side and entry and stop and entry[1]:
        entries = entry[1]
        stop_value = stop[0]
        price_targets = [t.value for t in targets if t.unit == "price"]
        low, high = min(entries), max(entries)
        if price_targets and stop_value < low and all(t > high for t in price_targets):
            side = "LONG"
            inferred_side = True
        elif price_targets and stop_value > high and all(t < low for t in price_targets):
            side = "SHORT"
            inferred_side = True

    symbol = str(instrument["symbol"]) if instrument else None
    missing: list[str] = []
    reasons: list[str] = []

    def add_missing(field: str, value: Any, specific: str | None = None) -> None:
        if value:
            return
        missing.append(field)
        reasons.append(field)
        if specific and specific != field:
            reasons.append(specific)

    add_missing("symbol", symbol)
    add_missing("side", side)
    add_missing("entry", entry, entry_reason)
    add_missing("stop_loss", stop, stop_reason)
    add_missing("targets", targets, target_reason)

    if not side and not entry and not stop:
        if is_promo:
            return ParseResult("NON_SIGNAL", None, ("promo",))
        return ParseResult("NON_SIGNAL", None, tuple(dict.fromkeys(reasons + ["no_signal_fields"])))
    if missing:
        if is_promo:
            return ParseResult("NON_SIGNAL", None, ("promo",))
        return ParseResult("INCOMPLETE", None, tuple(dict.fromkeys(reasons)))

    assert symbol is not None and side is not None and entry is not None and stop is not None
    assert instrument is not None
    entry_type, entries, entry_note = entry
    stop_loss, stop_note, extra_stops = stop
    signal = ExtractedSignal(
        symbol=symbol,
        side=side,
        entry_type=entry_type,
        entries=tuple(entries),
        entry_note=entry_note,
        stop_loss=stop_loss,
        stop_note=stop_note,
        extra_stops=extra_stops,
        targets=tuple(targets),
        target_note=target_note,
        leverage=leverage,
        confidence=1.0,
        warnings=(),
        base_asset=instrument["base_asset"],
        quote_asset=instrument["quote_asset"],
        market_type=instrument["market_type"],
        asset_class=instrument["asset_class"],
        exchange=instrument["exchange"],
    )
    warnings, confidence = _validate(signal)
    contradictions = [w for w in warnings if w in _CONTRADICTION_WARNINGS]
    if contradictions:
        return ParseResult(
            "INCOMPLETE", None, tuple(dict.fromkeys(["contradictory_levels", *contradictions]))
        )
    identity_warnings = []
    if instrument.get("quote_asset") is None:
        identity_warnings.append("missing_quote_currency")
    if instrument.get("asset_class") is None:
        identity_warnings.append("missing_asset_class")
    if instrument.get("market_type") is None:
        identity_warnings.append("missing_market_type")
    warnings = [*identity_warnings, *warnings]
    if _STOP_MANAGEMENT_RE.search(normalized):
        warnings = [*warnings, "conditional_stop_management_unmodeled"]
    if inferred_side:
        warnings = ["side_inferred_from_levels", *warnings]
        confidence = round(max(0.0, confidence - 0.05), 2)
    if warnings or confidence != 1.0:
        signal = replace(signal, confidence=confidence, warnings=tuple(warnings))
    return ParseResult("SIGNAL", signal, ())
