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
_THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_SPACES_RE = re.compile(r"[ \t\u00a0\u200c\u200e\u200f]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_SENTENCE_PERIOD_RE = re.compile(r"(?<=\d)\.(?=\s*$)")


def normalize_text(text: str) -> str:
    """Return a matching-friendly copy while preserving the message meaning."""
    s = unicodedata.normalize("NFKC", text or "")
    s = s.translate(_DIGITS)
    s = s.replace("ي", "ی").replace("ك", "ک")
    s = s.replace("٫", ".").replace("٬", ",")
    s = s.replace("−", "-").replace("–", "-").replace("—", "-")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = _KEYCAP_RE.sub(r"\1)", s)
    s = _DIGIT_UNDERSCORE_RE.sub("-", s)
    s = _THOUSANDS_RE.sub("", s)
    s = _SPACES_RE.sub(" ", s)
    s = "\n".join(line.strip() for line in s.split("\n"))
    s = _SENTENCE_PERIOD_RE.sub("", s)
    s = _BLANK_LINES_RE.sub("\n\n", s)
    return s.strip()
