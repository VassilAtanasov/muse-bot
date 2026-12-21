"""High-level buy-the-dip live start and tick orchestration."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import UTC, datetime

from muse_bot.buy_the_dip.accounts import client_from_env
from muse_bot.buy_the_dip.broker_take_profit import plan_broker_take_profit_for_long
from muse_bot.buy_the_dip.activation import parse_activation_phrase
from muse_bot.buy_the_dip.config import BuyTheDipConfig
from muse_bot.buy_the_dip.campaign_halt import (
    drop_unplaced_pending_legs,
    halt_live_campaign_entries,
    open_broker_positions_tracked,
)
from muse_bot.buy_the_dip.constants import (
    HALT_MANUAL_STOP,
    HALT_START_FAILED,
    HALT_SUPERSEDED,
)
from muse_bot.buy_the_dip.live import assess_live_activation
from muse_bot.buy_the_dip.live_alerts import emit_buy_the_dip_alert
from muse_bot.buy_the_dip.live_lock import (
    buy_the_dip_tick_lock,
    buy_the_dip_tick_lock_path_for_db,
)
from muse_bot.buy_the_dip.live_reconcile import reconcile_buy_the_dip_portfolio
from muse_bot.buy_the_dip.live_tick import (
    require_fresh_quote,
    run_live_campaign_tick,
)
from muse_bot.buy_the_dip.persistence import (
    apply_live_start_transaction,
    delete_live_campaign,
    list_live_campaign_ids,
    list_live_campaigns_still_adding,
    load_campaign,
    upsert_campaign,
    upsert_campaign_with_leg_removals,
)
from muse_bot.buy_the_dip.campaign_bootstrap import new_paper_campaign
from muse_bot.buy_the_dip.rules import (
    init_campaign_indices,
    open_start_leg,
    validate_prompt_tp,
)
from muse_bot.buy_the_dip.sizing import next_leg_exceeds_live_long_cap
from muse_bot.etoro import EtoroClient, MissingCredentialsError
from muse_bot.quote_freshness import (
    QuoteFreshnessConfig,
    fresh_price,
    load_quote_freshness_config,
)
from muse_bot.storage import TradingStore


def start_live_campaign(
    *,
    store: TradingStore,
    cfg: BuyTheDipConfig,
    environ: Mapping[str, str],
    phrase: str,
    activation_time: datetime | None = None,
    instrument_id: int | None = None,
    client: EtoroClient | None = None,
    run_initial_tick: bool = True,
) -> str:
    decision = assess_live_activation(cfg)
    if not decision.allowed:
        raise ValueError("; ".join(decision.reasons))

    with buy_the_dip_tick_lock(buy_the_dip_tick_lock_path_for_db(store.path)):
        return _start_live_campaign_locked(
            store=store,
            cfg=cfg,
            environ=environ,
            phrase=phrase,
            activation_time=activation_time,
            instrument_id=instrument_id,
            client=client,
            run_initial_tick=run_initial_tick,
        )


def _start_live_campaign_locked(
    *,
    store: TradingStore,
    cfg: BuyTheDipConfig,
    environ: Mapping[str, str],
    phrase: str,
    activation_time: datetime | None,
    instrument_id: int | None,
    client: EtoroClient | None,
    run_initial_tick: bool,
) -> str:
    when = activation_time or datetime.now(UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    intent = parse_activation_phrase(phrase, activation_time=when)
    if intent.start_amount_usd + 1e-9 < cfg.live_min_leg_notional_usd:
        raise ValueError(
            f"start amount ${intent.start_amount_usd:g} below live minimum "
            f"${cfg.live_min_leg_notional_usd:g}"
        )

    live_client = client or client_from_env(environ)
    if instrument_id is None:
        if intent.instrument_id is not None:
            instrument_id = intent.instrument_id
        else:
            resolved = live_client.resolve_instrument(intent.symbol)
            instrument_id = int(resolved["instrumentId"])

    evaluated_at = when.astimezone(UTC).isoformat()
    rate = store.get_latest_rate(instrument_id)
    quote_cfg = load_quote_freshness_config()
    fresh, block_reasons = require_fresh_quote(
        fresh_price(
            store,
            instrument_id=instrument_id,
            symbol=intent.symbol,
            evaluated_at=evaluated_at,
            rate=rate,
            max_quote_age_minutes=quote_cfg.max_quote_age_minutes,
            max_candle_age_minutes=quote_cfg.max_candle_age_minutes,
            allow_candle_fallback=False,
        ),
        evaluated_at=evaluated_at,
        max_quote_age_minutes=quote_cfg.max_quote_age_minutes,
    )
    if fresh is None:
        raise ValueError("; ".join(block_reasons))

    p0 = fresh.ask
    validate_prompt_tp(tp_level=intent.tp_level, p0=p0)

    portfolio_reconcile = reconcile_buy_the_dip_portfolio(
        store, live_client, evaluated_at=when
    )
    if not portfolio_reconcile.ok:
        raise ValueError("; ".join(portfolio_reconcile.problems))

    prior_snapshots = tuple(
        copy.deepcopy(c) for c in list_live_campaigns_still_adding(store, None)
    )

    if next_leg_exceeds_live_long_cap(
        store,
        pending_notional_usd=intent.start_amount_usd,
        max_open_long_notional_usd=cfg.live_max_open_long_notional_usd,
    ):
        raise ValueError(
            "start would exceed live.max_open_long_notional_usd "
            f"${cfg.live_max_open_long_notional_usd:g}"
        )

    state = new_paper_campaign(
        phrase=phrase,
        symbol=intent.symbol,
        activation_time=when,
        p0=p0,
        start_amount_usd=intent.start_amount_usd,
        tp_level=intent.tp_level,
        instrument_id=instrument_id,
        config=cfg,
    )
    state.live_mode = True
    init_campaign_indices(state)
    open_start_leg(
        state,
        fill_ask=p0,
        when=when,
        min_leg_notional_usd=cfg.live_min_leg_notional_usd,
    )
    if state.positions:
        state.positions[0].place_pending = True
        start_pos = state.positions[0]
        tp_plan = plan_broker_take_profit_for_long(
            enabled=cfg.live_broker_take_profit,
            tp_level=state.tp_level,
            entry_price=start_pos.entry_price,
            current_bid=fresh.bid,
        )
        if tp_plan.skip_reason is not None:
            raise ValueError(tp_plan.skip_reason)
        if tp_plan.fail_closed:
            raise ValueError(tp_plan.skip_reason or "broker_tp_plan_fail_closed")

    superseded = list(list_live_campaigns_still_adding(store, None))
    superseded_removed_legs: dict[str, tuple[int, ...]] = {}
    for prior in superseded:
        halt_live_campaign_entries(
            prior, halt_reason=HALT_SUPERSEDED, when=when
        )
        superseded_removed_legs[prior.campaign_id] = drop_unplaced_pending_legs(prior)

    notices = list(portfolio_reconcile.notices)
    committed = False
    tick_legs_placed = 0
    try:
        apply_live_start_transaction(
            store,
            new_state=state,
            superseded=tuple(superseded),
            superseded_removed_legs=superseded_removed_legs,
        )
        committed = True
        for prior in superseded:
            emit_buy_the_dip_alert(
                store,
                "campaign_superseded",
                campaign_id=prior.campaign_id,
                symbol=prior.symbol,
                superseded_by=state.campaign_id,
            )

        if run_initial_tick:
            reloaded = load_campaign(store, state.campaign_id)
            if reloaded is None:
                raise ValueError("failed to load campaign after start commit")
            tick = run_live_campaign_tick(
                store=store,
                client=live_client,
                state=reloaded,
                cfg=cfg,
                fresh=fresh,
                evaluated_at=evaluated_at,
                phrase=phrase,
            )
            if tick.blocked:
                raise ValueError("; ".join(tick.block_reasons))
            tick_legs_placed = tick.legs_placed

        lines = [
            *notices,
            f"Live campaign started: {state.campaign_id}",
            f"P0 (causal ask): {p0:g}",
            f"instrument_id: {instrument_id}",
            f"Prompt TP: {state.tp_level:g} ({state.tp_source})",
            f"Start amount USD: {intent.start_amount_usd:g}",
        ]
        if superseded:
            stopped_ids = ", ".join(p.campaign_id for p in superseded)
            lines.append(f"Superseded campaigns: {stopped_ids}")
        if run_initial_tick:
            lines.append(f"Initial tick: legs_placed={tick_legs_placed}")
        return "\n".join(lines)
    except Exception:
        if committed:
            _rollback_live_start(
                store,
                new_campaign_id=state.campaign_id,
                prior_snapshots=prior_snapshots,
                when=when,
            )
        raise


def stop_live_campaigns(
    *,
    store: TradingStore,
    campaign_id: str | None = None,
    symbol: str | None = None,
) -> str:
    """Halt adding entries on active live campaigns; does not close broker positions."""
    with buy_the_dip_tick_lock(buy_the_dip_tick_lock_path_for_db(store.path)):
        return _stop_live_campaigns_locked(
            store=store,
            campaign_id=campaign_id,
            symbol=symbol,
        )


def _stop_live_campaigns_locked(
    *,
    store: TradingStore,
    campaign_id: str | None,
    symbol: str | None,
) -> str:
    when = datetime.now(UTC)
    if campaign_id is not None:
        loaded = load_campaign(store, campaign_id)
        candidates = []
        if (
            loaded is not None
            and loaded.live_mode
            and loaded.entry_enabled
            and (symbol is None or loaded.symbol == symbol)
        ):
            candidates.append(loaded)
    else:
        list_symbol = symbol
        candidates = list(list_live_campaigns_still_adding(store, list_symbol))

    if not candidates:
        return "no active campaigns to stop"

    summary_lines: list[str] = []
    for state in candidates:
        halt_live_campaign_entries(
            state, halt_reason=HALT_MANUAL_STOP, when=when
        )
        removed = drop_unplaced_pending_legs(state)
        upsert_campaign_with_leg_removals(store, state, removed)
        tracked = open_broker_positions_tracked(state)
        emit_buy_the_dip_alert(
            store,
            "campaign_stopped",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            halt_reason=HALT_MANUAL_STOP,
            open_positions_tracked=tracked,
            dropped_unplaced_legs=list(removed),
        )
        summary_lines.append(
            f"{state.campaign_id} symbol={state.symbol} "
            f"open_positions_tracked={tracked}"
        )

    return "Stopped campaigns:\n" + "\n".join(f"  {line}" for line in summary_lines)


def _rollback_live_start(
    store: TradingStore,
    *,
    new_campaign_id: str,
    prior_snapshots: tuple,
    when: datetime,
) -> None:
    failed = load_campaign(store, new_campaign_id)
    if failed is None:
        return
    placed = any(
        p.broker_position_id is not None or p.broker_order_id is not None
        for p in failed.positions
    )
    if placed:
        failed.entry_enabled = False
        failed.halt_reason = HALT_START_FAILED
        failed.halt_time = when
        upsert_campaign(store, failed)
        emit_buy_the_dip_alert(
            store,
            "start_failed_campaign_retained",
            campaign_id=new_campaign_id,
            symbol=failed.symbol,
        )
        return
    delete_live_campaign(store, new_campaign_id)
    for prior in prior_snapshots:
        upsert_campaign(store, prior)


def tick_all_live_campaigns(
    *,
    store: TradingStore,
    cfg: BuyTheDipConfig,
    environ: Mapping[str, str],
    evaluated_at: str | None = None,
    client: EtoroClient | None = None,
    quote_cfg: QuoteFreshnessConfig | None = None,
) -> str:
    decision = assess_live_activation(cfg)
    if not decision.allowed:
        raise ValueError("; ".join(decision.reasons))
    when = evaluated_at or datetime.now(UTC).isoformat()
    quote_cfg = quote_cfg or load_quote_freshness_config()
    when_dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
    if when_dt.tzinfo is None:
        when_dt = when_dt.replace(tzinfo=UTC)
    with buy_the_dip_tick_lock(buy_the_dip_tick_lock_path_for_db(store.path)):
        return _tick_all_live_campaigns_locked(
            store=store,
            cfg=cfg,
            environ=environ,
            when=when,
            when_dt=when_dt,
            client=client,
            quote_cfg=quote_cfg,
        )


def _tick_all_live_campaigns_locked(
    *,
    store: TradingStore,
    cfg: BuyTheDipConfig,
    environ: Mapping[str, str],
    when: str,
    when_dt: datetime,
    client: EtoroClient | None,
    quote_cfg: QuoteFreshnessConfig,
) -> str:
    try:
        live_client = client or client_from_env(environ)
    except MissingCredentialsError as exc:
        return f"buy-the-dip tick blocked: {exc}"

    portfolio_reconcile = reconcile_buy_the_dip_portfolio(
        store, live_client, evaluated_at=when_dt
    )
    if not portfolio_reconcile.ok:
        return "buy-the-dip tick blocked: " + "; ".join(portfolio_reconcile.problems)
    notice_lines = list(portfolio_reconcile.notices)

    lines: list[str] = []
    for campaign_id in list_live_campaign_ids(store):
        state = load_campaign(store, campaign_id)
        if state is None or not state.is_active():
            continue
        instrument_id = state.instrument_id
        if instrument_id is None:
            lines.append(f"{campaign_id}: blocked (missing instrument_id)")
            continue
        try:
            rate = store.get_latest_rate(instrument_id)
            fresh, block_reasons = require_fresh_quote(
                fresh_price(
                    store,
                    instrument_id=instrument_id,
                    symbol=state.symbol,
                    evaluated_at=when,
                    rate=rate,
                    max_quote_age_minutes=quote_cfg.max_quote_age_minutes,
                    max_candle_age_minutes=quote_cfg.max_candle_age_minutes,
                    allow_candle_fallback=False,
                ),
                evaluated_at=when,
                max_quote_age_minutes=quote_cfg.max_quote_age_minutes,
            )
            if fresh is None:
                lines.append(f"{campaign_id}: blocked ({'; '.join(block_reasons)})")
                continue
            result = run_live_campaign_tick(
                store=store,
                client=live_client,
                state=state,
                cfg=cfg,
                fresh=fresh,
                evaluated_at=when,
            )
            if result.blocked:
                lines.append(
                    f"{campaign_id}: blocked ({'; '.join(result.block_reasons)})"
                )
            else:
                lines.append(f"{campaign_id}: placed={result.legs_placed}")
        except Exception as exc:
            emit_buy_the_dip_alert(
                store,
                "tick_campaign_failed",
                campaign_id=campaign_id,
                symbol=state.symbol,
                error=type(exc).__name__,
                detail=str(exc),
            )
            lines.append(f"{campaign_id}: error ({type(exc).__name__}: {exc})")

    body = "\n".join(lines) if lines else "no active live campaigns"
    if notice_lines:
        return "\n".join([*notice_lines, "", body])
    return body
