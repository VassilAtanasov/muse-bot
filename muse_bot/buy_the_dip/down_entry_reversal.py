"""Down-step reversal-confirmed long entries on the ask path."""

from __future__ import annotations

from datetime import datetime

from muse_bot.buy_the_dip.constants import HALT_NOTIONAL_CAP, RUNG_DOWN_BASE
from muse_bot.buy_the_dip.quote_bar import ExportBar
from muse_bot.buy_the_dip.sizing import (
    apply_min_leg_notional_usd,
    down_leg_notional_usd,
)
from muse_bot.buy_the_dip.state import CampaignState, DownLegEventRecord


def bounce_reached(*, ask_high: float, low_ask: float, reversal_pct: float) -> bool:
    if low_ask <= 0:
        return False
    target = low_ask * (1.0 + reversal_pct / 100.0)
    return ask_high + 1e-12 >= target


def clear_down_armed(state: CampaignState) -> None:
    state.down_armed_rung = None
    state.down_armed_level = None
    state.down_armed_low_ask = None
    state.down_armed_notional_usd = None
    state.down_armed_at = None
    state.down_armed_leg_kind = None


def _encode_down_rung(index: int) -> int:
    return RUNG_DOWN_BASE + index


def _decode_down_rung(rung: int) -> int:
    return rung - RUNG_DOWN_BASE


def _log_event(
    state: CampaignState,
    *,
    when: datetime,
    rung: int,
    event: str,
    reason: str | None = None,
    level: float | None = None,
    low_ask: float | None = None,
    fill_price: float | None = None,
) -> None:
    state.down_leg_event_log.append(
        DownLegEventRecord(
            when=when,
            rung=rung,
            event=event,
            reason=reason,
            level=level,
            low_ask=low_ask,
            fill_price=fill_price,
        )
    )


def _new_position(state: CampaignState, **kwargs):
    from muse_bot.buy_the_dip import rules as r

    return r._new_position(state, **kwargs)


def _exceeds_cap(state: CampaignState, extra: float, cap: float) -> bool:
    from muse_bot.buy_the_dip import rules as r

    return r._exceeds_cap(state, extra, cap)


def _effective_cap(
    state: CampaignState, leg_kind: str, max_open_notional_usd: float
) -> float:
    from muse_bot.buy_the_dip.rules import effective_max_open_notional_usd

    return effective_max_open_notional_usd(
        max_open_notional_usd=max_open_notional_usd,
        leg_kind=leg_kind,
        new_rung_cap_reserve_fraction=state.new_rung_cap_reserve_fraction,
    )


def _halt(state: CampaignState, reason: str, when: datetime) -> None:
    from muse_bot.buy_the_dip import rules as r

    r._halt(state, reason, when)


def _deepest_down_index_touched(
    state: CampaignState, bar: ExportBar, *, from_index: int, down_leg_cap: int
) -> int | None:
    if state.down_levels is None or not bar.ask_observable:
        return None
    highest: int | None = None
    limit = min(down_leg_cap, len(state.down_levels) - 1)
    for ix in range(from_index, limit + 1):
        low = bar.ask_low
        if low is not None and low <= state.down_levels[ix] + 1e-12:
            highest = ix
        else:
            break
    return highest


def _arm_down_index(
    state: CampaignState,
    *,
    down_index: int,
    when: datetime,
    touch_low: float,
    notional: float,
) -> None:
    assert state.down_levels is not None
    level = state.down_levels[down_index]
    rung = _encode_down_rung(down_index)
    if rung in state.consumed_rungs:
        return
    leg_kind = "down_repeat" if rung in state.ever_filled_down_rungs else "down"
    state.down_armed_rung = rung
    state.down_armed_level = level
    state.down_armed_low_ask = touch_low
    state.down_armed_notional_usd = notional
    state.down_armed_at = when
    state.down_armed_leg_kind = leg_kind
    _log_event(state, when=when, rung=rung, event="ARM", level=level, low_ask=touch_low)


def _fill_armed(state: CampaignState, *, when: datetime, fill_ask: float) -> bool:
    if state.down_armed_rung is None or state.down_armed_notional_usd is None:
        return False
    rung = state.down_armed_rung
    down_ix = _decode_down_rung(rung)
    notional = state.down_armed_notional_usd
    leg_kind = state.down_armed_leg_kind or "down"
    state.positions.append(
        _new_position(
            state,
            rung=rung,
            notional_usd=notional,
            fill_price=fill_ask,
            when=when,
            leg_kind=leg_kind,
        )
    )
    state.consumed_rungs.add(rung)
    state.ever_filled_down_rungs.add(rung)
    state.max_down_step_reached = max(state.max_down_step_reached, down_ix)
    _log_event(
        state,
        when=when,
        rung=rung,
        event="FILL",
        fill_price=fill_ask,
        level=state.down_armed_level,
        low_ask=state.down_armed_low_ask,
    )
    clear_down_armed(state)
    return True


def _drop_armed(state: CampaignState, *, when: datetime, reason: str) -> None:
    if state.down_armed_rung is None:
        return
    _log_event(
        state,
        when=when,
        rung=state.down_armed_rung,
        event="DROP",
        reason=reason,
        level=state.down_armed_level,
        low_ask=state.down_armed_low_ask,
    )
    clear_down_armed(state)


def process_rearm_on_bar(state: CampaignState, bar: ExportBar, when: datetime) -> None:
    """Re-open filled down rungs when price bounces to the prior rung level."""
    if state.down_levels is None or not bar.ask_observable or bar.ask_high is None:
        return
    max_step = state.max_down_step_reached
    if max_step < 1:
        return
    floor_ix = max(1, max_step - state.rearm_window_rungs)
    for k in range(floor_ix, max_step + 1):
        rung = _encode_down_rung(k)
        if rung not in state.consumed_rungs:
            continue
        prior = state.down_levels[k - 1]
        if bar.ask_high + 1e-12 >= prior:
            state.consumed_rungs.discard(rung)
            _log_event(
                state,
                when=when,
                rung=rung,
                event="REARM",
                level=prior,
            )


def process_down_reversal_on_bar(
    state: CampaignState,
    bar: ExportBar,
    when: datetime,
    *,
    max_open_notional_usd: float,
    min_leg_notional_usd: float | None,
    down_leg_cap: int,
    notional_growth: float,
    down_entry_reversal_pct: float,
) -> None:
    if not bar.ask_observable:
        return
    if state.down_levels is None:
        return

    process_rearm_on_bar(state, bar, when)

    ask_low = bar.ask_low
    ask_high = bar.ask_high
    assert ask_low is not None and ask_high is not None

    if state.down_armed_rung is not None:
        state.down_armed_low_ask = min(state.down_armed_low_ask or ask_low, ask_low)
        low_track = state.down_armed_low_ask or ask_low
        level = state.down_armed_level
        if level is not None and bounce_reached(
            ask_high=ask_high,
            low_ask=low_track,
            reversal_pct=down_entry_reversal_pct,
        ):
            fill_ask = min(level, ask_high)
            extra = state.down_armed_notional_usd or 0.0
            leg_kind = state.down_armed_leg_kind or "down"
            cap_limit = _effective_cap(state, leg_kind, max_open_notional_usd)
            if _exceeds_cap(state, extra, cap_limit):
                if leg_kind == "down_repeat":
                    _drop_armed(state, when=when, reason="repeat_cap")
                    return
                _halt(state, HALT_NOTIONAL_CAP, when)
                return
            _fill_armed(state, when=when, fill_ask=fill_ask)
        elif level is not None and ask_high > level + 1e-12:
            _drop_armed(state, when=when, reason="rose_above_rung")

    if state.down_armed_rung is not None:
        return

    from_ix = 1
    deepest = _deepest_down_index_touched(
        state, bar, from_index=from_ix, down_leg_cap=down_leg_cap
    )
    if deepest is None:
        return
    for ix in range(from_ix, deepest):
        rung = _encode_down_rung(ix)
        if rung in state.consumed_rungs:
            continue
    notional = down_leg_notional_usd(
        state.start_amount_usd, deepest, notional_growth=notional_growth
    )
    if min_leg_notional_usd is not None:
        notional = apply_min_leg_notional_usd(notional, min_leg_notional_usd)
    leg_kind = (
        "down_repeat"
        if _encode_down_rung(deepest) in state.ever_filled_down_rungs
        else "down"
    )
    cap_limit = _effective_cap(state, leg_kind, max_open_notional_usd)
    if _exceeds_cap(state, notional, cap_limit):
        if leg_kind == "down_repeat":
            return
        _halt(state, HALT_NOTIONAL_CAP, when)
        return
    _arm_down_index(
        state,
        down_index=deepest,
        when=when,
        touch_low=ask_low,
        notional=notional,
    )
