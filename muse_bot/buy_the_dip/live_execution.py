"""Idempotent live leg place for buy-the-dip (long, broker TP; no bot TP close)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from muse_bot.buy_the_dip.broker_take_profit import plan_broker_take_profit_for_long
from muse_bot.buy_the_dip.config import BuyTheDipConfig
from muse_bot.buy_the_dip.constants import (
    EXIT_REASON_BROKER_TP_SKIP,
    HALT_BROKER_TP_SKIP,
    HALT_START_REJECTED,
    RUNG_START,
)
from muse_bot.buy_the_dip.live_alerts import emit_buy_the_dip_alert
from muse_bot.buy_the_dip.persistence import (
    leg_blocks_new_placement,
    persist_leg_and_campaign_atomic,
    upsert_campaign,
    upsert_leg_position,
)
from muse_bot.buy_the_dip.sizing import apply_min_leg_notional_usd
from muse_bot.buy_the_dip.state import CampaignPosition, CampaignState
from muse_bot.etoro import (
    EtoroClient,
    order_id_from_open_response,
    order_lookup_state_rejected,
    resolve_position_id_after_place,
    sl_tp_rates_from_open_response,
)
from muse_bot.broker.order_resolve import (
    LiveOrderResolveTiming,
    poll_submitted_order_resolution,
)
from muse_bot.storage import TradingStore

_EXIT_REASON_BROKER_REJECTED = "broker_rejected"


class BuyTheDipLiveExecutionError(RuntimeError):
    """Fail-closed buy-the-dip live execution error."""


@dataclass(frozen=True)
class LegPlaceResult:
    position: CampaignPosition
    placed: bool
    notes: tuple[str, ...]


def order_resolve_timing_from_config(
    cfg: BuyTheDipConfig,
) -> LiveOrderResolveTiming:
    return LiveOrderResolveTiming(
        resolution_deadline_seconds=cfg.live_order_resolve_deadline_seconds,
        order_lookup_delay_seconds=cfg.live_order_lookup_delay_seconds,
    )


def leg_place_request_id(campaign_id: str, leg_index: int) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"buy-the-dip-leg:{campaign_id}:{leg_index}")


def finalize_rejected_leg(
    *,
    store: TradingStore,
    state: CampaignState,
    position: CampaignPosition,
    broker_error: str | None,
    when: datetime | None = None,
) -> None:
    when = when or datetime.now(tz=UTC)
    position.closed = True
    position.place_pending = False
    position.broker_unresolved = False
    position.exit_time = when
    position.exit_reason = _EXIT_REASON_BROKER_REJECTED
    if broker_error:
        position.exit_price = None
    upsert_leg_position(store, state.campaign_id, position)
    emit_buy_the_dip_alert(
        store,
        "leg_place_rejected",
        campaign_id=state.campaign_id,
        symbol=state.symbol,
        rung=position.rung,
        broker_order_id=position.broker_order_id,
        error=broker_error or "rejected",
    )
    is_start = position.leg_kind == "start" or position.rung == RUNG_START
    if is_start and state.entry_enabled:
        state.entry_enabled = False
        state.halt_reason = HALT_START_REJECTED
        state.halt_time = when
        emit_buy_the_dip_alert(
            store,
            "campaign_halt",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            reason=HALT_START_REJECTED,
            broker_error=broker_error,
        )
    upsert_campaign(store, state)


def void_live_leg_broker_tp_skip(
    *,
    store: TradingStore,
    state: CampaignState,
    position: CampaignPosition,
    skip_reason: str,
    when: datetime | None = None,
) -> None:
    """Mark a leg that cannot be placed with broker TP (no phantom open leg)."""
    when = when or datetime.now(tz=UTC)
    position.closed = True
    position.place_pending = False
    position.broker_unresolved = False
    position.exit_time = when
    position.exit_reason = EXIT_REASON_BROKER_TP_SKIP
    upsert_leg_position(store, state.campaign_id, position)
    is_start = position.leg_kind == "start" or position.rung == RUNG_START
    if is_start and state.entry_enabled:
        state.entry_enabled = False
        state.halt_reason = HALT_BROKER_TP_SKIP
        state.halt_time = when
        emit_buy_the_dip_alert(
            store,
            "campaign_halt",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            reason=HALT_BROKER_TP_SKIP,
            detail=skip_reason,
        )
    upsert_campaign(store, state)


def place_live_leg(
    *,
    store: TradingStore,
    client: EtoroClient,
    state: CampaignState,
    position: CampaignPosition,
    leverage: int,
    cfg: BuyTheDipConfig | None = None,
    current_bid: float | None = None,
    resolve_timing: LiveOrderResolveTiming | None = None,
    min_leg_notional_usd: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> LegPlaceResult:
    if position.broker_position_id is not None:
        return LegPlaceResult(
            position=position, placed=False, notes=("already_linked",)
        )

    if leg_blocks_new_placement(store, state.campaign_id, position.leg_index):
        if position.broker_order_id is not None:
            return _resolve_submitted_order(
                store,
                client,
                state,
                position,
                resolve_timing=resolve_timing,
                sleep=sleep,
                monotonic=monotonic,
            )
        if position.place_pending and position.place_request_id is not None:
            raise BuyTheDipLiveExecutionError(
                f"pending place for rung={position.rung} without broker order; "
                "fail closed (no re-place)"
            )
        raise BuyTheDipLiveExecutionError(
            f"rung={position.rung} blocked by persisted ledger state"
        )

    tp_plan = plan_broker_take_profit_for_long(
        enabled=cfg.live_broker_take_profit if cfg is not None else False,
        tp_level=state.tp_level,
        entry_price=position.entry_price,
        current_bid=current_bid,
    )
    if tp_plan.skip_reason is not None:
        emit_buy_the_dip_alert(
            store,
            "leg_place_tp_skipped",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            rung=position.rung,
            reason=tp_plan.skip_reason,
        )
        if tp_plan.fail_closed:
            raise BuyTheDipLiveExecutionError(tp_plan.skip_reason)
        void_live_leg_broker_tp_skip(
            store=store,
            state=state,
            position=position,
            skip_reason=tp_plan.skip_reason,
        )
        return LegPlaceResult(
            position=position, placed=False, notes=(tp_plan.skip_reason,)
        )

    request_id = leg_place_request_id(state.campaign_id, position.leg_index)
    position.place_request_id = str(request_id)
    positions_before = client.list_open_position_ids()
    position.place_pending = True
    if state.live_mode and min_leg_notional_usd is not None:
        position.notional_usd = apply_min_leg_notional_usd(
            position.notional_usd, min_leg_notional_usd
        )
    upsert_leg_position(store, state.campaign_id, position)
    try:
        response = client.place_market_order_by_amount(
            instrument_id=state.instrument_id or 0,
            is_buy=True,
            amount=position.notional_usd,
            leverage=leverage,
            take_profit_rate=tp_plan.take_profit_rate,
            idempotency_request_id=str(request_id),
        )
    except Exception as exc:
        position.broker_unresolved = True
        upsert_leg_position(store, state.campaign_id, position)
        emit_buy_the_dip_alert(
            store,
            "leg_place_failed",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            rung=position.rung,
            error=type(exc).__name__,
        )
        raise BuyTheDipLiveExecutionError(
            f"broker leg place failed for rung={position.rung}"
        ) from exc

    _, response_take = sl_tp_rates_from_open_response(response)
    if (
        tp_plan.take_profit_rate is not None
        and response_take is not None
        and abs(response_take - tp_plan.take_profit_rate)
        > 1e-9 * max(abs(response_take), abs(tp_plan.take_profit_rate), 1.0)
    ):
        emit_buy_the_dip_alert(
            store,
            "leg_place_tp_adjusted",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            rung=position.rung,
            requested_tp=tp_plan.take_profit_rate,
            broker_tp=response_take,
        )

    order_id = order_id_from_open_response(response)
    position.broker_order_id = order_id
    position.broker_unresolved = True
    upsert_leg_position(store, state.campaign_id, position)

    timing = resolve_timing or LiveOrderResolveTiming()
    resolution = resolve_position_id_after_place(
        client,
        place_response=response,
        instrument_id=state.instrument_id or 0,
        is_buy=True,
        positions_before=positions_before,
        sleep=sleep,
        monotonic=monotonic,
        resolution_deadline_seconds=timing.resolution_deadline_seconds,
        order_lookup_delay_seconds=timing.order_lookup_delay_seconds,
        order_lookup_timeout_seconds=timing.order_lookup_timeout_seconds,
    )
    position_id = resolution.position_id if resolution is not None else None
    if (
        position_id is None
        and resolution is not None
        and order_lookup_state_rejected(resolution.lookup_status)
    ):
        finalize_rejected_leg(
            store=store,
            state=state,
            position=position,
            broker_error=resolution.lookup_error,
        )
        return LegPlaceResult(
            position=position, placed=False, notes=("broker_rejected",)
        )
    if position_id is None and order_id is not None:
        polled = poll_submitted_order_resolution(
            client,
            order_id=order_id,
            instrument_id=state.instrument_id,
            is_buy=True,
            timing=timing,
            sleep=sleep,
            monotonic=monotonic,
        )
        if polled.outcome == "rejected":
            finalize_rejected_leg(
                store=store,
                state=state,
                position=position,
                broker_error=polled.broker_error,
            )
            return LegPlaceResult(
                position=position, placed=False, notes=("broker_rejected",)
            )
        if polled.outcome == "ambiguous":
            raise BuyTheDipLiveExecutionError(
                f"ambiguous broker fills for rung={position.rung}"
            )
        if polled.outcome == "resolved":
            position_id = polled.position_id
    if position_id is None:
        emit_buy_the_dip_alert(
            store,
            "leg_place_unresolved",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            rung=position.rung,
            broker_order_id=order_id,
        )
        position.broker_unresolved = True
        position.place_pending = True
        upsert_leg_position(store, state.campaign_id, position)
        return LegPlaceResult(position=position, placed=False, notes=("unresolved",))

    position.broker_position_id = position_id
    position.broker_unresolved = False
    position.place_pending = False
    persist_leg_and_campaign_atomic(store, state, position)
    emit_buy_the_dip_alert(
        store,
        "leg_open",
        campaign_id=state.campaign_id,
        symbol=state.symbol,
        rung=position.rung,
        leg_index=position.leg_index,
        notional_usd=position.notional_usd,
        broker_position_id=position_id,
    )
    method = (
        resolution.method if resolution is not None and resolution.method else "poll"
    )
    return LegPlaceResult(position=position, placed=True, notes=(method or "poll",))


def _resolve_submitted_order(
    store: TradingStore,
    client: EtoroClient,
    state: CampaignState,
    position: CampaignPosition,
    *,
    resolve_timing: LiveOrderResolveTiming | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> LegPlaceResult:
    if position.broker_order_id is None:
        raise BuyTheDipLiveExecutionError(
            f"missing broker_order_id for leg_index={position.leg_index}"
        )
    timing = resolve_timing or LiveOrderResolveTiming()
    polled = poll_submitted_order_resolution(
        client,
        order_id=position.broker_order_id,
        instrument_id=state.instrument_id,
        is_buy=True,
        timing=timing,
        sleep=sleep,
        monotonic=monotonic,
    )
    if polled.outcome == "rejected":
        finalize_rejected_leg(
            store=store,
            state=state,
            position=position,
            broker_error=polled.broker_error,
        )
        return LegPlaceResult(
            position=position, placed=False, notes=("broker_rejected",)
        )
    if polled.outcome == "ambiguous":
        raise BuyTheDipLiveExecutionError(
            f"ambiguous broker fills for rung={position.rung}"
        )
    resolved_id = polled.position_id
    if resolved_id is None:
        emit_buy_the_dip_alert(
            store,
            "leg_place_unresolved",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            rung=position.rung,
            broker_order_id=position.broker_order_id,
        )
        position.broker_unresolved = True
        position.place_pending = True
        upsert_leg_position(store, state.campaign_id, position)
        return LegPlaceResult(position=position, placed=False, notes=("unresolved",))
    position.broker_position_id = resolved_id
    position.broker_unresolved = False
    position.place_pending = False
    persist_leg_and_campaign_atomic(store, state, position)
    return LegPlaceResult(
        position=position, placed=False, notes=("resolved_existing_order",)
    )


def resume_unresolved_legs(
    *,
    store: TradingStore,
    client: EtoroClient,
    state: CampaignState,
    leverage: int,
    resolve_timing: LiveOrderResolveTiming | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    for position in state.positions:
        if position.closed or position.broker_position_id is not None:
            continue
        if not (
            position.broker_order_id is not None
            or position.place_pending
            or position.broker_unresolved
        ):
            continue
        if position.broker_order_id is not None:
            _resolve_submitted_order(
                store,
                client,
                state,
                position,
                resolve_timing=resolve_timing,
                sleep=sleep,
                monotonic=monotonic,
            )
        elif position.place_pending and position.place_request_id is not None:
            raise BuyTheDipLiveExecutionError(
                f"pending place without order for rung={position.rung}"
            )
