"""Shared helpers for buy-the-dip tests."""

from __future__ import annotations

from datetime import UTC, datetime

from muse_bot.buy_the_dip.constants import RUNG_DOWN_BASE
from muse_bot.buy_the_dip.campaign_bootstrap import new_paper_campaign
from muse_bot.buy_the_dip.rung_schedule import compound_down_levels
from muse_bot.buy_the_dip.rules import process_ask_entry_bar
from muse_bot.buy_the_dip.state import CampaignState
from muse_bot.buy_the_dip.quote_bar import ExportBar

SYNTHETIC_T0 = datetime(2026, 11, 3, 14, 0, tzinfo=UTC)


def btd_test_bar(
    when: datetime,
    *,
    bid_open: float,
    bid_high: float,
    bid_low: float,
    bid_close: float | None = None,
    ask_open: float | None = None,
    ask_high: float | None = None,
    ask_low: float | None = None,
    ask_close: float | None = None,
    spread: float = 0.1,
) -> ExportBar:
    bc = bid_close if bid_close is not None else bid_low
    ao = ask_open if ask_open is not None else bid_open + spread
    ah = ask_high if ask_high is not None else bid_high + spread
    al = ask_low if ask_low is not None else bid_low + spread
    ac = ask_close if ask_close is not None else bc + spread
    return ExportBar(
        timestamp=when,
        bid_open=bid_open,
        bid_high=bid_high,
        bid_low=bid_low,
        bid_close=bc,
        ask_open=ao,
        ask_high=ah,
        ask_low=al,
        ask_close=ac,
        source="test",
    )


def new_campaign_state(
    *,
    p0: float = 1000.0,
    start_amount_usd: float = 500.0,
    tp_level: float = 1010.0,
    t0: datetime = SYNTHETIC_T0,
) -> CampaignState:
    return new_paper_campaign(
        phrase="test",
        symbol="SPX500",
        activation_time=t0,
        p0=p0,
        start_amount_usd=start_amount_usd,
        tp_level=tp_level,
        instrument_id=27,
    )


def down_level(state: CampaignState, index: int) -> float:
    levels = compound_down_levels(state.p0, down_step_pct=state.down_step_pct)
    return levels[index]


def encode_down(index: int) -> int:
    return RUNG_DOWN_BASE + index


def run_touch_bounce(
    state: CampaignState,
    *,
    when_touch: datetime,
    rung_index: int,
    when_fill: datetime,
    reversal_pct: float = 0.05,
) -> None:
    level = down_level(state, rung_index)
    touch = btd_test_bar(
        when_touch,
        bid_open=level + 1,
        bid_high=level + 1,
        bid_low=level - 1,
        ask_low=level - 0.05,
        ask_high=level + 0.01,
    )
    process_ask_entry_bar(
        state,
        touch,
        when_touch,
        max_open_notional_usd=50_000.0,
        min_leg_notional_usd=None,
        down_leg_cap=40,
    )
    low_ask = level - 0.05
    bounce = low_ask * (1.0 + reversal_pct / 100.0)
    fill = btd_test_bar(
        when_fill,
        bid_open=level,
        bid_high=level,
        bid_low=level - 0.1,
        ask_low=low_ask,
        ask_high=bounce + 0.02,
        ask_close=bounce,
    )
    process_ask_entry_bar(
        state,
        fill,
        when_fill,
        max_open_notional_usd=50_000.0,
        min_leg_notional_usd=None,
        down_leg_cap=40,
    )
