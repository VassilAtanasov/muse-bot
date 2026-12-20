"""Manual activation phrase parsing for buy-the-dip."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from muse_bot.buy_the_dip.constants import DEFAULT_SYMBOL, SPX500_INSTRUMENT_ID

_START_AT_FIRST_RE = re.compile(
    r"^\s*start\s+at\s+(?P<start_at_b>\d+(?:\.\d+)?)\s+(?:live\s+)?(?:new\s+)?"
    r"(?P<amount>\d+(?:\.\d+)?)\s+buy\s+the\s+dip\s+"
    r"(?P<symbol>\w+)\s+TP\s+(?P<tp>\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)
_START_AMOUNT_AT_RE = re.compile(
    r"^\s*start\s+(?:live\s+)?(?:new\s+)?(?P<amount>\d+(?:\.\d+)?)\s+at\s+"
    r"(?P<start_at_c>\d+(?:\.\d+)?)\s+buy\s+the\s+dip\s+"
    r"(?P<symbol>\w+)\s+TP\s+(?P<tp>\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)
_START_RE = re.compile(
    r"^\s*start\s+(?:live\s+)?(?:(?:at\s+(?P<start_at_a>\d+(?:\.\d+)?)\s+)|)"
    r"(?:new\s+)?(?P<amount>\d+(?:\.\d+)?)\s+buy\s+the\s+dip\s+"
    r"(?P<symbol>\w+)\s+TP\s+(?P<tp>\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)

_ACTIVATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    _START_AT_FIRST_RE,
    _START_AMOUNT_AT_RE,
    _START_RE,
)


@dataclass(frozen=True)
class ActivationIntent:
    phrase: str
    symbol: str
    activation_time: datetime
    start_amount_usd: float
    tp_level: float
    start_at_price: float | None = None
    instrument_id: int | None = None


def _start_at_from_groups(groups: dict[str, str | None]) -> float | None:
    for key in ("start_at_b", "start_at_c", "start_at_a"):
        raw = groups.get(key)
        if raw:
            return float(raw)
    return None


def parse_activation_phrase(phrase: str, activation_time: datetime) -> ActivationIntent:
    text = phrase.strip()
    for pattern in _ACTIVATION_PATTERNS:
        match = pattern.match(text)
        if match is not None:
            groups = match.groupdict()
            symbol = match.group("symbol").upper()
            amount = float(match.group("amount"))
            tp = float(match.group("tp"))
            price = _start_at_from_groups(groups)
            when = (
                activation_time
                if activation_time.tzinfo
                else activation_time.replace(tzinfo=UTC)
            )
            iid = SPX500_INSTRUMENT_ID if symbol == DEFAULT_SYMBOL else None
            return ActivationIntent(
                phrase=text,
                symbol=symbol,
                activation_time=when,
                start_amount_usd=amount,
                tp_level=tp,
                start_at_price=price,
                instrument_id=iid,
            )
    raise ValueError(f"unsupported buy-the-dip activation phrase: {phrase!r}")


def campaign_identity(symbol: str, activation_time: datetime) -> str:
    when = (
        activation_time
        if activation_time.tzinfo
        else activation_time.replace(tzinfo=UTC)
    )
    return f"btd-{symbol}-{int(when.timestamp())}"
