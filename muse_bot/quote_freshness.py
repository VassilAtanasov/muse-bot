"""Stream-quote freshness for live Buy the Dip (no REST or candle fallback)."""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from muse_bot.storage import StoredRate, TradingStore

PriceSource = Literal["quote"]
DEFAULT_MAX_QUOTE_AGE_MINUTES = 3.0
QUOTE_FUTURE_SKEW_MINUTES = 2.0
DEFAULT_QUOTE_CONFIG_PATH = Path("config/quote-freshness.toml")


@dataclass(frozen=True)
class QuoteFreshnessConfig:
    max_quote_age_minutes: float = DEFAULT_MAX_QUOTE_AGE_MINUTES
    max_candle_age_minutes: float = DEFAULT_MAX_QUOTE_AGE_MINUTES


@dataclass(frozen=True)
class FreshPrice:
    bid: float
    ask: float
    source: PriceSource
    reference_timestamp: str
    age_minutes: float


def load_quote_freshness_config(
    path: Path | None = DEFAULT_QUOTE_CONFIG_PATH,
) -> QuoteFreshnessConfig:
    if path is None or not path.is_file():
        return QuoteFreshnessConfig()
    try:
        with path.open("rb") as handle:
            loaded = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return QuoteFreshnessConfig()
    section = loaded.get("quote_freshness", {})
    if not isinstance(section, dict):
        return QuoteFreshnessConfig()
    quote_age = _positive_float(section.get("max_quote_age_minutes"))
    return QuoteFreshnessConfig(
        max_quote_age_minutes=quote_age
        if quote_age is not None
        else DEFAULT_MAX_QUOTE_AGE_MINUTES,
    )


def quote_age_minutes(
    *,
    evaluated_at: str,
    rate_timestamp: str,
) -> float:
    try:
        evaluated = _parse_timestamp(evaluated_at)
        quote_moment = _parse_timestamp(rate_timestamp)
    except ValueError:
        return float("inf")
    delta_minutes = (evaluated - quote_moment).total_seconds() / 60.0
    if delta_minutes < -QUOTE_FUTURE_SKEW_MINUTES:
        return float("inf")
    if delta_minutes < 0:
        return 0.0
    return delta_minutes


def fresh_price(
    store: TradingStore,
    *,
    instrument_id: int,
    symbol: str,
    evaluated_at: str,
    rate: StoredRate | None,
    max_quote_age_minutes: float,
    max_candle_age_minutes: float | None = None,
    allow_candle_fallback: bool = False,
    candle_interval: str | None = None,
    spread_cache: dict[int, float] | None = None,
) -> FreshPrice | None:
    _ = (
        symbol,
        max_candle_age_minutes,
        allow_candle_fallback,
        candle_interval,
        spread_cache,
    )
    if rate is None:
        rate = store.get_latest_stream_rate(instrument_id)
    if rate is None:
        return None
    quote_age = quote_age_minutes(
        evaluated_at=evaluated_at,
        rate_timestamp=rate.timestamp,
    )
    if quote_age > max_quote_age_minutes:
        return None
    return FreshPrice(
        bid=float(rate.bid),
        ask=float(rate.ask),
        source="quote",
        reference_timestamp=rate.timestamp,
        age_minutes=quote_age,
    )


def stale_quote_skip_reason(
    *,
    evaluated_at: str,
    rate: StoredRate | None,
    max_quote_age_minutes: float,
    allow_candle_fallback: bool,
) -> str:
    _ = allow_candle_fallback
    if rate is None:
        return "stream quote: no streamed snapshot, pausing"
    quote_age = quote_age_minutes(
        evaluated_at=evaluated_at,
        rate_timestamp=rate.timestamp,
    )
    return (
        f"stream quote: age {quote_age:.1f}m > {max_quote_age_minutes:g}m, "
        "pausing until fresh WebSocket quotes resume"
    )


def median_spread_width_cached(
    store: TradingStore,
    instrument_id: int,
    *,
    symbol: str,
    cache: dict[int, float] | None,
) -> float:
    if cache is not None and instrument_id in cache:
        return cache[instrument_id]
    measured = store.median_rate_spread_width(instrument_id)
    width = float(measured) if measured is not None and measured > 0 else 0.05
    if cache is not None:
        cache[instrument_id] = width
    _ = symbol
    return width


def _positive_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)