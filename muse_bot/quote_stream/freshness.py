"""Stream quote freshness: distinguish recent rates, quiet carry, and true staleness."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from muse_bot.quote_freshness import quote_age_minutes
from muse_bot.storage import parse_api_datetime

StreamFreshnessState = Literal["fresh", "quiet_carry", "stale"]


@dataclass(frozen=True)
class InstrumentStreamFreshness:
    state: StreamFreshnessState
    reason: str
    age_seconds: float


def assess_instrument_stream_freshness(
    *,
    instrument_id: int,
    rate_timestamp: str | None,
    evaluated_at: str,
    subscribed: bool,
    transport_live: bool,
    transport_quiet_ok: bool,
    stream_stale_seconds: float,
) -> InstrumentStreamFreshness:
    """Classify stream quote freshness for one subscribed instrument."""
    _ = instrument_id
    if not subscribed:
        return InstrumentStreamFreshness(
            state="stale", reason="not_subscribed", age_seconds=0.0
        )
    if not transport_live:
        return InstrumentStreamFreshness(
            state="stale", reason="transport_down", age_seconds=0.0
        )
    if not transport_quiet_ok:
        return InstrumentStreamFreshness(
            state="stale", reason="transport_stall", age_seconds=0.0
        )
    if rate_timestamp is None:
        return InstrumentStreamFreshness(
            state="stale", reason="no_stream_rate", age_seconds=0.0
        )
    try:
        age_seconds = max(
            0.0,
            (
                parse_api_datetime(evaluated_at) - parse_api_datetime(rate_timestamp)
            ).total_seconds(),
        )
    except (TypeError, ValueError):
        return InstrumentStreamFreshness(
            state="stale", reason="invalid_rate_timestamp", age_seconds=0.0
        )
    if age_seconds <= stream_stale_seconds:
        return InstrumentStreamFreshness(
            state="fresh", reason="recent_rate", age_seconds=age_seconds
        )
    return InstrumentStreamFreshness(
        state="quiet_carry",
        reason="unchanged_price_quiet_transport",
        age_seconds=age_seconds,
    )


def stream_rate_acceptable(freshness: InstrumentStreamFreshness) -> bool:
    return freshness.state in ("fresh", "quiet_carry")


def stream_rate_usable_for_decisions(
    freshness: InstrumentStreamFreshness,
    *,
    rate_timestamp: str,
    evaluated_at: str,
    max_quote_age_minutes: float,
) -> bool:
    """Stream row is acceptable only if it would pass the book ``fresh_price`` quote gate."""
    if not stream_rate_acceptable(freshness):
        return False
    return (
        quote_age_minutes(
            evaluated_at=evaluated_at,
            rate_timestamp=rate_timestamp,
        )
        <= max_quote_age_minutes
    )
