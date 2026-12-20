"""Broker-side take profit on live long leg opens (eToro TakeProfitRate)."""

from __future__ import annotations

import math
from dataclasses import dataclass

DEFAULT_BROKER_TP_MIN_GAP_FRACTION = 0.0005

EXIT_REASON_TAKE_PROFIT_BROKER = "take_profit_broker"


@dataclass(frozen=True)
class BrokerTakeProfitPlan:
    take_profit_rate: float | None = None
    skip_reason: str | None = None
    fail_closed: bool = False


def plan_broker_take_profit_for_long(
    *,
    enabled: bool,
    tp_level: float,
    entry_price: float,
    current_bid: float | None,
    min_gap_fraction: float = DEFAULT_BROKER_TP_MIN_GAP_FRACTION,
) -> BrokerTakeProfitPlan:
    if not enabled:
        return BrokerTakeProfitPlan()
    if not math.isfinite(tp_level) or tp_level <= 0:
        return BrokerTakeProfitPlan(
            skip_reason="broker_take_profit: invalid campaign tp_level",
            fail_closed=True,
        )
    if not math.isfinite(entry_price) or entry_price <= 0:
        return BrokerTakeProfitPlan(
            skip_reason="broker_take_profit: invalid leg entry_price",
            fail_closed=True,
        )
    if tp_level <= entry_price:
        return BrokerTakeProfitPlan(
            skip_reason=(
                "broker_take_profit: tp_level must be above long entry "
                f"(tp={tp_level:g} entry={entry_price:g})"
            ),
            fail_closed=True,
        )
    if current_bid is not None and math.isfinite(current_bid):
        if tp_level <= current_bid:
            return BrokerTakeProfitPlan(
                skip_reason=(
                    "broker_take_profit: tp_level at or below current bid "
                    f"(tp={tp_level:g} bid={current_bid:g})"
                ),
                fail_closed=False,
            )
        gap = tp_level - current_bid
        min_gap = max(current_bid * min_gap_fraction, 1e-6)
        if gap < min_gap:
            return BrokerTakeProfitPlan(
                skip_reason=(
                    "broker_take_profit: tp too close to current bid for eToro "
                    f"(gap={gap:g} min_gap={min_gap:g})"
                ),
                fail_closed=False,
            )
    return BrokerTakeProfitPlan(take_profit_rate=tp_level)


def live_should_simulate_take_profit(live_mode: bool) -> bool:
    """Replay/paper simulates bid TP; live relies on broker TakeProfitRate only."""
    return not live_mode


def infer_broker_close_exit_reason(
    *,
    exit_price: float,
    tp_level: float,
    tolerance: float = 0.0005,
) -> str:
    scale = max(abs(exit_price), abs(tp_level), 1.0)
    if abs(exit_price - tp_level) <= tolerance * scale:
        return EXIT_REASON_TAKE_PROFIT_BROKER
    return "broker_closed"
