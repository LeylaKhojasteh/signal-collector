"""Structured output of the signal extractor."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class Target:
    value: float
    unit: str = "price"  # "price" or "percent"
    label: str | None = None
    condition: str | None = None


# Kept as a package-level alias for callers that prefer an explicit level name.
TargetLevel = Target


@dataclass(frozen=True)
class ExtractedSignal:
    symbol: str
    side: str  # "LONG" or "SHORT"
    entry_type: str  # "MARKET", "LIMIT", "ZONE", "STAGED"
    entries: tuple[float, ...]
    entry_note: str | None
    stop_loss: float
    stop_note: str | None
    targets: tuple[Target, ...]
    target_note: str | None
    leverage: str | None
    confidence: float
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["entries"] = list(self.entries)
        data["targets"] = [asdict(t) for t in self.targets]
        data["warnings"] = list(self.warnings)
        return data


@dataclass(frozen=True)
class ExtractedResult:
    """Outcome reported by a channel about an earlier signal (not a new signal)."""

    symbol: str | None
    event: str  # "TP_HIT", "ALL_TARGETS", "SL_HIT"
    target_number: int | None
    pnl_percent: float | None  # profit positive, loss negative, as stated by the channel
    duration_text: str | None
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ParseResult:
    message_type: str  # "SIGNAL", "RESULT", "INCOMPLETE", "NON_SIGNAL"
    signal: ExtractedSignal | None
    reasons: tuple[str, ...]
    result: ExtractedResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_type": self.message_type,
            "signal": self.signal.to_dict() if self.signal else None,
            "result": self.result.to_dict() if self.result else None,
            "reasons": list(self.reasons),
        }
