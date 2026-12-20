"""One live evaluation tick for an active buy-the-dip campaign."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from muse_bot.buy_the_dip.bid_ask_engine import process_live_quote_bar
from muse_bot.buy_the_dip.config import BuyTheDipConfig
from muse_bot.buy_the_dip.constants import HALT_ENTRY_WINDOW, RUNG_START
from muse_bot.buy_the_dip.live_alerts import emit_buy_the_dip_alert
from muse_bot.buy_the_dip.live_execution import (
    BuyTheDipLiveExecutionError,
    order_resolve_timing_from_config,
    place_live_leg,
    resume_unresolved_legs,
)
from muse_bot.buy_the_dip.live_reconcile import reconcile_live_campaign
from muse_bot.buy_the_dip.persistence import (
    book_has_unresolved_placement_rows,
    campaign_has_unresolved_placement_rows,
    leg_blocks_new_placement,
    upsert_campaign,
)
from muse_bot.buy_the_dip.rules import (
    init_campaign_indices,
    process_entry_window_halt,
)
from muse_bot.buy_the_dip.sizing import next_leg_exceeds_live_long_cap
from muse_bot.buy_the_dip.state import CampaignState
from muse_bot.etoro import EtoroClient
from muse_bot.quote_freshness import FreshPrice, stale_quote_skip_reason
from muse_bot.storage import TradingStore


@dataclass(frozen=True)
class BuyTheDipLiveTickResult:
    campaign_id: str
    blocked: bool
    block_reasons: tuple[str, ...]
    legs_placed: int


def run_live_campaign_tick(
    *,
    store: TradingStore,
    client: EtoroClient,
    state: CampaignState,
    cfg: BuyTheDipConfig,
    fresh: FreshPrice,
    evaluated_at: str,
    phrase: str = "live",
) -> BuyTheDipLiveTickResult:
    when = _parse_evaluated_at(evaluated_at)
    bid = fresh.bid
    ask = fresh.ask
    legs_placed = 0

    reconcile = reconcile_live_campaign(
        store,
        client,
        campaign_id=state.campaign_id,
        state=state,
        evaluated_at=when,
    )
    if not reconcile.ok:
        return BuyTheDipLiveTickResult(
            campaign_id=state.campaign_id,
            blocked=True,
            block_reasons=reconcile.problems,
            legs_placed=0,
        )

    process_entry_window_halt(state, when)
    if when >= state.entry_expires_at and state.entry_enabled:
        _halt(store, state, HALT_ENTRY_WINDOW, when)

    if bid + 1e-12 >= state.tp_level and state.entry_enabled:
        state.entry_enabled = False
        state.halt_reason = "take_profit"
        state.halt_time = when
        emit_buy_the_dip_alert(
            store,
            "campaign_tp_level_reached",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            tp_level=state.tp_level,
            bid=bid,
        )

    resolve_timing = order_resolve_timing_from_config(cfg)
    placement_blocked = campaign_has_unresolved_placement_rows(store, state.campaign_id)
    try:
        resume_unresolved_legs(
            store=store,
            client=client,
            state=state,
            leverage=cfg.live_leverage,
            resolve_timing=resolve_timing,
        )
    except BuyTheDipLiveExecutionError as exc:
        placement_blocked = True
        emit_buy_the_dip_alert(
            store,
            "tick_skip_new_placement",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            reason=str(exc),
        )

    if (
        not placement_blocked
        and not book_has_unresolved_placement_rows(store)
        and not campaign_has_unresolved_placement_rows(store, state.campaign_id)
    ):
        if RUNG_START not in state.consumed_rungs:
            init_campaign_indices(state)
        process_live_quote_bar(
            state,
            bid=bid,
            ask=ask,
            when=when,
            max_open_notional_usd=cfg.live_max_open_long_notional_usd,
            min_leg_notional_usd=cfg.live_min_leg_notional_usd,
            down_leg_cap=cfg.down_leg_cap,
            intrabar_path=cfg.policies.intrabar_path,
        )

    for pos in state.positions:
        if pos.closed:
            continue
        if pos.broker_position_id is not None:
            continue
        if pos.broker_unresolved:
            continue
        if pos.place_pending and pos.place_request_id is not None:
            continue
        if pos.broker_order_id is not None and pos.broker_position_id is None:
            continue
        if leg_blocks_new_placement(store, state.campaign_id, pos.leg_index):
            continue
        if next_leg_exceeds_live_long_cap(
            store,
            pending_notional_usd=pos.notional_usd,
            max_open_long_notional_usd=cfg.live_max_open_long_notional_usd,
        ):
            emit_buy_the_dip_alert(
                store,
                "live_long_cap_skip",
                campaign_id=state.campaign_id,
                symbol=state.symbol,
                rung=pos.rung,
                max_cap=cfg.live_max_open_long_notional_usd,
            )
            continue
        try:
            result = place_live_leg(
                store=store,
                client=client,
                state=state,
                position=pos,
                leverage=cfg.live_leverage,
                cfg=cfg,
                current_bid=bid,
                resolve_timing=resolve_timing,
                min_leg_notional_usd=cfg.live_min_leg_notional_usd,
            )
            if result.placed:
                legs_placed += 1
        except BuyTheDipLiveExecutionError as exc:
            emit_buy_the_dip_alert(
                store,
                "tick_blocked_place",
                campaign_id=state.campaign_id,
                symbol=state.symbol,
                reason=str(exc),
            )
            upsert_campaign(store, state)
            return BuyTheDipLiveTickResult(
                campaign_id=state.campaign_id,
                blocked=True,
                block_reasons=(str(exc),),
                legs_placed=legs_placed,
            )

    upsert_campaign(store, state)
    _ = phrase
    return BuyTheDipLiveTickResult(
        campaign_id=state.campaign_id,
        blocked=False,
        block_reasons=(),
        legs_placed=legs_placed,
    )


def require_fresh_quote(
    fresh: FreshPrice | None,
    *,
    evaluated_at: str,
    max_quote_age_minutes: float,
) -> tuple[FreshPrice | None, tuple[str, ...]]:
    if fresh is None:
        return None, ("stale_or_missing_quote",)
    if fresh.age_minutes > max_quote_age_minutes:
        reason = stale_quote_skip_reason(
            evaluated_at=evaluated_at,
            rate=None,
            max_quote_age_minutes=max_quote_age_minutes,
            allow_candle_fallback=False,
        )
        return None, (reason,)
    return fresh, ()


def _halt(
    store: TradingStore,
    state: CampaignState,
    reason: str,
    when: datetime,
) -> None:
    if not state.entry_enabled:
        return
    state.entry_enabled = False
    state.halt_reason = reason
    state.halt_time = when
    emit_buy_the_dip_alert(
        store,
        "campaign_halt",
        campaign_id=state.campaign_id,
        symbol=state.symbol,
        reason=reason,
    )


def _parse_evaluated_at(evaluated_at: str) -> datetime:
    when = datetime.fromisoformat(evaluated_at.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC)
