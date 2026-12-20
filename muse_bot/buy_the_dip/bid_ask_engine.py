"""Bid/ask replay for long buy-the-dip (ask entries, bid exits)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from muse_bot.buy_the_dip.constants import (
    RUNG_START,
)
from muse_bot.buy_the_dip.rules import (
    init_campaign_indices,
    open_start_leg,
    process_ask_entry_bar,
    process_entry_window_halt,
    process_take_profit_paper,
)
from muse_bot.buy_the_dip.state import CampaignState
from muse_bot.buy_the_dip.quote_bar import ExportBar


@dataclass(frozen=True)
class BidAskReplayMetrics:
    realized_pnl: float
    unrealized_pnl_bid: float | None
    unrealized_pnl_ask_proxy: float
    peak_exposure: float
    max_drawdown_bid: float
    max_drawdown_ask_proxy: float
    additions: int
    open_count: int
    leg_counts: dict[str, int]


def replay_campaign_bid_ask(
    state: CampaignState,
    bars: tuple[ExportBar, ...],
    *,
    intrabar_path: str,
    continuation_after_entry_end: bool = True,
    max_open_notional_usd: float,
    min_leg_notional_usd: float | None = None,
    down_leg_cap: int = 40,
    live_mode: bool = False,
) -> tuple[CampaignState, BidAskReplayMetrics]:
    if RUNG_START not in state.consumed_rungs:
        init_campaign_indices(state)
    additions_before = len(state.positions)
    peak_exposure = 0.0
    max_dd_bid = 0.0
    max_dd_ask_proxy = 0.0
    eq_high_bid = 0.0
    eq_high_ask = 0.0
    pending_t0: ExportBar | None = None

    for bar in bars:
        when = _aware(bar.timestamp)
        if when < state.t0:
            continue
        if not continuation_after_entry_end and when > state.entry_expires_at:
            break

        if when == _aware(state.t0):
            _process_t0_bar(state, bar, live_mode=live_mode)
            pending_t0 = bar
            peak_exposure, eq_high_bid, max_dd_bid, eq_high_ask, max_dd_ask_proxy = (
                _update_metrics(
                    state,
                    bar,
                    peak_exposure,
                    eq_high_bid,
                    max_dd_bid,
                    eq_high_ask,
                    max_dd_ask_proxy,
                )
            )
            continue

        if pending_t0 is not None and when > _aware(state.t0):
            _process_bar_slice(
                state,
                pending_t0,
                event_time=when,
                intrabar_path=intrabar_path,
                max_open_notional_usd=max_open_notional_usd,
                min_leg_notional_usd=min_leg_notional_usd,
                down_leg_cap=down_leg_cap,
                live_mode=live_mode,
            )
            pending_t0 = None

        _process_bar_slice(
            state,
            bar,
            event_time=when,
            intrabar_path=intrabar_path,
            max_open_notional_usd=max_open_notional_usd,
            min_leg_notional_usd=min_leg_notional_usd,
            down_leg_cap=down_leg_cap,
            live_mode=live_mode,
        )
        peak_exposure, eq_high_bid, max_dd_bid, eq_high_ask, max_dd_ask_proxy = (
            _update_metrics(
                state,
                bar,
                peak_exposure,
                eq_high_bid,
                max_dd_bid,
                eq_high_ask,
                max_dd_ask_proxy,
            )
        )

    leg_counts = _leg_kind_counts(state)
    return state, BidAskReplayMetrics(
        realized_pnl=_realized(state),
        unrealized_pnl_bid=_mark_bid(state, bars[-1] if bars else None),
        unrealized_pnl_ask_proxy=_mark_ask_proxy(state, bars[-1] if bars else None),
        peak_exposure=peak_exposure,
        max_drawdown_bid=max_dd_bid,
        max_drawdown_ask_proxy=max_dd_ask_proxy,
        additions=len(state.positions) - additions_before,
        open_count=len(state.open_positions()),
        leg_counts=leg_counts,
    )


def _process_t0_bar(state: CampaignState, bar: ExportBar, *, live_mode: bool) -> None:
    when = _aware(bar.timestamp)
    process_entry_window_halt(state, when)
    if RUNG_START not in state.consumed_rungs:
        init_campaign_indices(state)
        ask = bar.ask_open if bar.ask_observable else state.p0
        open_start_leg(state, fill_ask=ask or state.p0, when=when)
    if not live_mode and bar.bid_high is not None:
        process_take_profit_paper(state, bar.bid_high, when)


def _process_bar_slice(
    state: CampaignState,
    bar: ExportBar,
    *,
    event_time: datetime,
    intrabar_path: str,
    max_open_notional_usd: float,
    min_leg_notional_usd: float | None,
    down_leg_cap: int,
    live_mode: bool,
) -> None:
    process_entry_window_halt(state, event_time)
    if not live_mode and bar.bid_high is not None:
        if process_take_profit_paper(state, bar.bid_high, event_time):
            return
    _ = intrabar_path  # reserved for future path-ordered ask slices
    if state.entry_enabled and event_time < state.entry_expires_at:
        process_ask_entry_bar(
            state,
            bar,
            event_time,
            max_open_notional_usd=max_open_notional_usd,
            min_leg_notional_usd=min_leg_notional_usd,
            down_leg_cap=down_leg_cap,
        )


def _realized(state: CampaignState) -> float:
    return sum(
        ((p.exit_price or p.entry_price) - p.entry_price) * p.size
        for p in state.positions
        if p.closed and p.exit_price is not None
    )


def _mark_bid(state: CampaignState, bar: ExportBar | None) -> float | None:
    if bar is None:
        return None
    total = 0.0
    for pos in state.open_positions():
        total += (bar.bid_close - pos.entry_price) * pos.size
    return total


def _mark_ask_proxy(state: CampaignState, bar: ExportBar | None) -> float:
    if bar is None or not bar.ask_observable or bar.ask_close is None:
        return 0.0
    total = 0.0
    for pos in state.open_positions():
        total += (bar.ask_close - pos.entry_price) * pos.size
    return total


def _update_metrics(
    state: CampaignState,
    bar: ExportBar,
    peak_exposure: float,
    eq_high_bid: float,
    max_dd_bid: float,
    eq_high_ask: float,
    max_dd_ask_proxy: float,
) -> tuple[float, float, float, float, float]:
    exposure = sum(p.entry_price * p.size for p in state.open_positions())
    peak_exposure = max(peak_exposure, exposure)
    realized = _realized(state)
    bid_u = _mark_bid(state, bar) or 0.0
    eq_bid = realized + bid_u
    eq_high_bid = max(eq_high_bid, eq_bid)
    max_dd_bid = max(max_dd_bid, eq_high_bid - eq_bid)
    ask_u = _mark_ask_proxy(state, bar)
    eq_ask = realized + ask_u
    eq_high_ask = max(eq_high_ask, eq_ask)
    max_dd_ask_proxy = max(max_dd_ask_proxy, eq_high_ask - eq_ask)
    return peak_exposure, eq_high_bid, max_dd_bid, eq_high_ask, max_dd_ask_proxy


def _leg_kind_counts(state: CampaignState) -> dict[str, int]:
    counts: dict[str, int] = {"start": 0, "down": 0, "down_repeat": 0}
    for p in state.positions:
        if p.leg_kind in counts:
            counts[p.leg_kind] += 1
    return counts


def _aware(when: datetime) -> datetime:
    if when.tzinfo is None:
        return when.replace(tzinfo=UTC)
    return when


def process_live_quote_bar(
    state: CampaignState,
    *,
    bid: float,
    ask: float,
    when: datetime,
    max_open_notional_usd: float,
    min_leg_notional_usd: float | None = None,
    down_leg_cap: int = 40,
    intrabar_path: str = "open_high_low_close",
) -> None:
    """One live evaluation instant as a degenerate export bar (no paper TP)."""
    bar = ExportBar(
        timestamp=when,
        bid_open=bid,
        bid_high=bid,
        bid_low=bid,
        bid_close=bid,
        ask_open=ask,
        ask_high=ask,
        ask_low=ask,
        ask_close=ask,
        source="live_quote",
    )
    _process_bar_slice(
        state,
        bar,
        event_time=when,
        intrabar_path=intrabar_path,
        max_open_notional_usd=max_open_notional_usd,
        min_leg_notional_usd=min_leg_notional_usd,
        down_leg_cap=down_leg_cap,
        live_mode=True,
    )
