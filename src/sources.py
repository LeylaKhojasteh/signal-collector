"""Single authoritative active-source list (``channels.md``)."""
from __future__ import annotations

import re
from pathlib import Path

from src.config import PROJECT_ROOT

CHANNELS_FILE = PROJECT_ROOT / "channels.md"
_ACTIVE_SOURCE_RE = re.compile(r"^\d+\.\s+`@([^`]+)`")
_ACTIVE_ID_RE = re.compile(r"^\d+\.\s+.*`(\d+)`")


def active_sources_from_channels_md(path: Path | str = CHANNELS_FILE) -> list[str | int]:
    """Return the active channel list from ``channels.md`` in file order."""
    text = Path(path).read_text(encoding="utf-8")
    out: list[str | int] = []
    for line in text.splitlines():
        match = _ACTIVE_SOURCE_RE.match(line)
        if match:
            out.append(match.group(1))
            continue
        match = _ACTIVE_ID_RE.match(line)
        if match:
            out.append(int(match.group(1)))
    return out
