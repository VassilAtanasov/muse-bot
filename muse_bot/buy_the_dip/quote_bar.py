"""Bid/ask bar shape used by Buy the Dip strategy (live degenerate bars and tests)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ExportBar:
    timestamp: datetime
    bid_open: float
    bid_high: float
    bid_low: float
    bid_close: float
    ask_open: float | None = None
    ask_high: float | None = None
    ask_low: float | None = None
    ask_close: float | None = None
    source: str = "unknown"

    @property
    def ask_observable(self) -> bool:
        return (
            self.ask_open is not None
            and self.ask_high is not None
            and self.ask_low is not None
            and self.ask_close is not None
        )