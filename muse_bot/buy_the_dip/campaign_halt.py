"""Shared halt helpers for stopping or superseding live campaigns."""

from __future__ import annotations

from datetime import datetime

from muse_bot.buy_the_dip.state import CampaignPosition, CampaignState


def leg_is_unplaced_pending(pos: CampaignPosition) -> bool:
    if pos.closed:
        return False
    if not pos.place_pending:
        return False
    if pos.broker_position_id is not None or pos.broker_order_id is not None:
        return False
    return True


def drop_unplaced_pending_legs(state: CampaignState) -> tuple[int, ...]:
    """Remove legs that were never sent to the broker; return dropped leg_index values."""
    removed: list[int] = []
    kept: list[CampaignPosition] = []
    for pos in state.positions:
        if leg_is_unplaced_pending(pos):
            removed.append(pos.leg_index)
            state.consumed_rungs.discard(pos.rung)
        else:
            kept.append(pos)
    state.positions = kept
    if state.positions:
        state.next_leg_index = max(p.leg_index for p in state.positions) + 1
    else:
        state.next_leg_index = 1
    _clear_down_arm(state)
    return tuple(removed)


def halt_live_campaign_entries(
    state: CampaignState,
    *,
    halt_reason: str,
    when: datetime,
) -> None:
    state.entry_enabled = False
    state.halt_reason = halt_reason
    state.halt_time = when
    _clear_down_arm(state)


def _clear_down_arm(state: CampaignState) -> None:
    state.down_armed_rung = None
    state.down_armed_level = None
    state.down_armed_low_ask = None
    state.down_armed_notional_usd = None
    state.down_armed_at = None
    state.down_armed_leg_kind = None


def open_broker_positions_tracked(state: CampaignState) -> int:
    return sum(
        1
        for p in state.open_positions()
        if p.broker_position_id is not None or p.broker_order_id is not None
    )