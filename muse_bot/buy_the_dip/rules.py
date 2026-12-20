"""Campaign rules: start leg, halts, take-profit (long)."""

from __future__ import annotations

from datetime import UTC, datetime

from muse_bot.buy_the_dip.constants import (
    HALT_ENTRY_WINDOW,
    RUNG_START,
)
from muse_bot.buy_the_dip.rung_schedule import compound_down_levels
from muse_bot.buy_the_dip.sizing import (
    apply_min_leg_notional_usd,
    leg_units_for_notional,
    open_long_notional_usd,
)
from muse_bot.buy_the_dip.state import CampaignPosition, CampaignState
from muse_bot.buy_the_dip.quote_bar import ExportBar


def ensure_down_levels(state: CampaignState) -> None:
    if state.down_levels is None:
        state.down_levels = compound_down_levels(
            state.p0, down_step_pct=state.down_step_pct
        )


def init_campaign_indices(state: CampaignState) -> None:
    from muse_bot.buy_the_dip.down_entry_reversal import clear_down_armed

    state.max_down_step_reached = 0
    clear_down_armed(state)
    ensure_down_levels(state)


def open_start_leg(
    state: CampaignState,
    *,
    fill_ask: float,
    when: datetime,
    min_leg_notional_usd: float | None = None,
) -> None:
    if RUNG_START in state.consumed_rungs:
        return
    notional = state.start_amount_usd
    if min_leg_notional_usd is not None:
        notional = apply_min_leg_notional_usd(notional, min_leg_notional_usd)
    state.positions.append(
        _new_position(
            state,
            rung=RUNG_START,
            notional_usd=notional,
            fill_price=fill_ask,
            when=when,
            leg_kind="start",
        )
    )
    state.consumed_rungs.add(RUNG_START)


def process_entry_window_halt(state: CampaignState, when: datetime) -> None:
    if state.entry_enabled and when >= state.entry_expires_at:
        _halt(state, HALT_ENTRY_WINDOW, when)


def process_take_profit_paper(
    state: CampaignState,
    bid_high: float,
    when: datetime,
) -> bool:
    if bid_high + 1e-12 < state.tp_level:
        return False
    hit = False
    exit_px = state.tp_level
    for pos in state.positions:
        if pos.closed:
            continue
        pos.closed = True
        pos.exit_time = when
        pos.exit_price = exit_px
        pos.exit_reason = "take_profit_broker"
        hit = True
    if hit:
        state.entry_enabled = False
        state.halt_reason = "take_profit"
        state.halt_time = when
    return hit


def _exceeds_cap(
    state: CampaignState, extra_notional: float, max_open_notional_usd: float
) -> bool:
    total = open_long_notional_usd(state.positions)
    return total + extra_notional > max_open_notional_usd + 1e-9


def effective_max_open_notional_usd(
    *,
    max_open_notional_usd: float,
    leg_kind: str,
    new_rung_cap_reserve_fraction: float,
) -> float:
    """Repeat legs use the non-reserved slice; start/down use the full cap."""
    if leg_kind == "down_repeat":
        return max_open_notional_usd * (1.0 - new_rung_cap_reserve_fraction)
    return max_open_notional_usd


def _halt(state: CampaignState, reason: str, when: datetime) -> None:
    if not state.entry_enabled:
        return
    state.entry_enabled = False
    state.halt_reason = reason
    state.halt_time = when if when.tzinfo else when.replace(tzinfo=UTC)


def _new_position(
    state: CampaignState,
    *,
    rung: int,
    notional_usd: float,
    fill_price: float,
    when: datetime,
    leg_kind: str,
) -> CampaignPosition:
    leg_index = state.next_leg_index
    state.next_leg_index += 1
    units = leg_units_for_notional(notional_usd, fill_price)
    return CampaignPosition(
        rung=rung,
        leg_index=leg_index,
        notional_usd=notional_usd,
        entry_time=when,
        entry_price=fill_price,
        size=units,
        leg_kind=leg_kind,
    )


def process_ask_entry_bar(
    state: CampaignState,
    bar: ExportBar,
    when: datetime,
    *,
    max_open_notional_usd: float,
    min_leg_notional_usd: float | None,
    down_leg_cap: int,
) -> None:
    if not state.entry_enabled or when >= state.entry_expires_at:
        return
    if not bar.ask_observable:
        return
    ensure_down_levels(state)
    from muse_bot.buy_the_dip.down_entry_reversal import process_down_reversal_on_bar

    process_down_reversal_on_bar(
        state,
        bar,
        when,
        max_open_notional_usd=max_open_notional_usd,
        min_leg_notional_usd=min_leg_notional_usd,
        down_leg_cap=down_leg_cap,
        notional_growth=state.notional_growth,
        down_entry_reversal_pct=state.down_entry_reversal_pct,
    )


def validate_prompt_tp(*, tp_level: float, p0: float) -> None:
    if tp_level <= 0 or not (tp_level > p0):
        raise ValueError("TP must be strictly above P0 for long campaigns")
