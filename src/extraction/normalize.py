"""Text normalization used only for matching; raw stored text is untouched."""
from __future__ import annotations

import re
import unicodedata

_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)
_KEYCAP_RE = re.compile(r"([0-9])\ufe0f?\u20e3")
_DIGIT_UNDERSCORE_RE = re.compile(r"(?<=\d)_(?=\d)")
# A leading-zero comma is a decimal comma (0,123 -> 0.123), never a thousands
# separator. Other comma groups are only treated as thousands when they form a
# standard nonzero 1-3 digit first group; anything else is left in place so the
# parser can reject it as ambiguous instead of silently changing the scale.
_LEADING_ZERO_DECIMAL_RE = re.compile(r"(?<![\d.,])0,(\d{1,6})(?!\d)")
_THOUSANDS_RE = re.compile(r"(?<![\d.])([1-9]\d{0,2})((?:,\d{3})+)(?!\d)")
_SPACES_RE = re.compile(r"[ \t\u00a0\u200c\u200e\u200f]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_SENTENCE_PERIOD_RE = re.compile(r"(?<=\d)\.(?=\s*$)")
_BIDI_ISOLATE_RE = re.compile(r"[\u2066-\u2069]")
_MARKDOWN_UNDERSCORE_RE = re.compile(r"(?<![A-Za-z0-9])__|__(?![A-Za-z0-9])")


def normalize_text(text: str) -> str:
    """Return a matching-friendly copy while preserving the message meaning."""
    s = unicodedata.normalize("NFKC", text or "")
    s = s.translate(_DIGITS)
    s = s.replace("ي", "ی").replace("ك", "ک")
    s = s.replace("٫", ".").replace("٬", ",")
    s = s.replace("−", "-").replace("–", "-").replace("—", "-")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = _BIDI_ISOLATE_RE.sub("", s)
    # Markdown emphasis/code markers are presentation only; numbers and
    # tickers are frequently wrapped in them (for example `1) 0.2` or
    # `**Target 1**` or ``Entry Zone: `1 - 2` ``). Keep raw messages untouched.
    s = s.replace("`", "")
    s = s.replace("**", "")
    s = _MARKDOWN_UNDERSCORE_RE.sub("", s)
    s = _KEYCAP_RE.sub(r"\1)", s)
    s = _DIGIT_UNDERSCORE_RE.sub("-", s)
    s = _LEADING_ZERO_DECIMAL_RE.sub(r"0.\1", s)
    s = _THOUSANDS_RE.sub(lambda m: m.group(1) + m.group(2).replace(",", ""), s)
    s = _SPACES_RE.sub(" ", s)
    s = "\n".join(line.strip() for line in s.split("\n"))
    s = _SENTENCE_PERIOD_RE.sub("", s)
    s = _BLANK_LINES_RE.sub("\n\n", s)
    return s.strip()
