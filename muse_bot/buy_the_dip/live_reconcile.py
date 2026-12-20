"""Reconcile buy-the-dip live campaigns against the dedicated long portfolio."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from muse_bot.buy_the_dip.broker_take_profit import (
    EXIT_REASON_TAKE_PROFIT_BROKER,
    infer_broker_close_exit_reason,
)
from muse_bot.buy_the_dip.live_alerts import emit_buy_the_dip_alert
from muse_bot.buy_the_dip.persistence import (
    all_live_linked_broker_position_ids,
    list_live_campaign_ids,
    load_campaign,
    upsert_campaign,
    upsert_leg_position,
)
from muse_bot.buy_the_dip.state import CampaignState
from muse_bot.etoro import (
    BrokerClosedTrade,
    BrokerOpenPosition,
    EtoroClient,
    trade_history_index_for_min_date,
)
from muse_bot.storage import TradingStore


@dataclass(frozen=True)
class BuyTheDipReconcileResult:
    ok: bool
    problems: tuple[str, ...]
    notices: tuple[str, ...] = ()


def reconcile_buy_the_dip_portfolio(
    store: TradingStore,
    client: EtoroClient,
    *,
    sync_broker_closes: bool = True,
    evaluated_at: datetime | None = None,
) -> BuyTheDipReconcileResult:
    if sync_broker_closes:
        when = evaluated_at or datetime.now(UTC)
        sync_all_live_broker_closed_legs(store, client, evaluated_at=when)
    problems: list[str] = []
    notices: list[str] = []
    linked_all = all_live_linked_broker_position_ids(store)
    book_instruments: set[int] = set()

    for campaign_id in list_live_campaign_ids(store):
        state = load_campaign(store, campaign_id)
        if state is not None and state.instrument_id is not None:
            book_instruments.add(state.instrument_id)
        leg_result = reconcile_live_campaign_legs(
            store, client, campaign_id=campaign_id
        )
        problems.extend(leg_result.problems)

    broker_positions = _broker_longs(client, instrument_id=None)
    broker_by_id = {p.position_id: p for p in broker_positions}
    for broker_id in broker_by_id:
        if broker_id not in linked_all:
            problems.append(f"orphan broker long position_id={broker_id}")

    for broker in broker_positions:
        if book_instruments and broker.instrument_id not in book_instruments:
            notices.append(
                "portfolio long on other instrument_id="
                f"{broker.instrument_id} position_id={broker.position_id}"
            )

    return BuyTheDipReconcileResult(
        ok=not problems,
        problems=tuple(problems),
        notices=tuple(notices),
    )


def reconcile_live_campaign(
    store: TradingStore,
    client: EtoroClient,
    *,
    campaign_id: str,
    state: CampaignState | None = None,
    sync_broker_closes: bool = True,
    evaluated_at: datetime | None = None,
) -> BuyTheDipReconcileResult:
    if sync_broker_closes:
        when = evaluated_at or datetime.now(UTC)
        loaded = state or load_campaign(store, campaign_id)
        if loaded is not None and loaded.live_mode:
            sync_broker_closed_legs(store, client, loaded, evaluated_at=when)
    return reconcile_live_campaign_legs(store, client, campaign_id=campaign_id)


def reconcile_live_campaign_legs(
    store: TradingStore,
    client: EtoroClient,
    *,
    campaign_id: str,
) -> BuyTheDipReconcileResult:
    problems: list[str] = []
    state = load_campaign(store, campaign_id)
    if state is None:
        return BuyTheDipReconcileResult(
            ok=False, problems=(f"unknown campaign {campaign_id!r}",)
        )
    if not state.live_mode:
        return BuyTheDipReconcileResult(ok=True, problems=())

    instrument_id = state.instrument_id
    broker_positions = _broker_longs(client, instrument_id)
    broker_by_id = {p.position_id: p for p in broker_positions}

    for pos in state.positions:
        if pos.closed:
            continue
        if pos.broker_position_id is None and not pos.broker_unresolved:
            if not pos.place_pending:
                problems.append(
                    f"{campaign_id}: open leg rung={pos.rung} missing broker_id"
                )
            continue
        if pos.broker_position_id is None:
            if pos.broker_unresolved or pos.place_pending:
                continue
            continue
        broker = broker_by_id.get(pos.broker_position_id)
        if broker is None:
            problems.append(
                f"{campaign_id}: broker position {pos.broker_position_id} "
                f"missing for rung={pos.rung}"
            )
            continue
        if (
            broker is not None
            and instrument_id is not None
            and broker.instrument_id != instrument_id
        ):
            problems.append(
                f"{campaign_id}: broker position {pos.broker_position_id} "
                "wrong instrument"
            )

    return BuyTheDipReconcileResult(ok=not problems, problems=tuple(problems))


def _broker_longs(
    client: EtoroClient,
    instrument_id: int | None,
) -> tuple[BrokerOpenPosition, ...]:
    longs = tuple(p for p in client.list_open_broker_positions() if p.is_buy)
    if instrument_id is None:
        return longs
    return tuple(p for p in longs if p.instrument_id == instrument_id)


def sync_all_live_broker_closed_legs(
    store: TradingStore,
    client: EtoroClient,
    *,
    evaluated_at: datetime,
) -> int:
    closed = 0
    cache: dict[str, dict[int, BrokerClosedTrade]] = {}
    for campaign_id in list_live_campaign_ids(store):
        state = load_campaign(store, campaign_id)
        if state is None or not state.live_mode:
            continue
        closed += sync_broker_closed_legs(
            store,
            client,
            state,
            evaluated_at=evaluated_at,
            trade_history_cache=cache,
        )
    return closed


def sync_broker_closed_legs(
    store: TradingStore,
    client: EtoroClient,
    state: CampaignState,
    *,
    evaluated_at: datetime,
    trade_history_cache: dict[str, dict[int, BrokerClosedTrade]] | None = None,
) -> int:
    open_ids = client.list_open_position_ids()
    cache = trade_history_cache if trade_history_cache is not None else {}
    closed_count = 0
    for pos in state.positions:
        if pos.closed:
            continue
        if pos.broker_position_id is None:
            continue
        if pos.broker_position_id in open_ids:
            continue
        exit_price: float | None = None
        exit_time = evaluated_at
        exit_reason = "broker_closed"
        min_date = _trade_history_min_date(pos.entry_time)
        try:
            history = trade_history_index_for_min_date(
                client, min_date=min_date, cache=cache
            )
            closed_trade = history.get(pos.broker_position_id)
        except Exception:
            closed_trade = None
        if closed_trade is not None:
            exit_price = closed_trade.close_rate
            exit_time = _parse_close_timestamp(closed_trade.close_timestamp)
            if exit_price is not None:
                exit_reason = infer_broker_close_exit_reason(
                    exit_price=exit_price,
                    tp_level=state.tp_level,
                )
        pos.closed = True
        pos.broker_unresolved = False
        pos.place_pending = False
        pos.exit_time = exit_time
        pos.exit_price = exit_price
        pos.exit_reason = exit_reason
        upsert_leg_position(store, state.campaign_id, pos)
        closed_count += 1
        emit_buy_the_dip_alert(
            store,
            "leg_broker_closed",
            campaign_id=state.campaign_id,
            symbol=state.symbol,
            rung=pos.rung,
            broker_position_id=pos.broker_position_id,
            exit_reason=exit_reason,
            exit_price=exit_price,
        )
    if closed_count and not state.open_positions():
        tp_related = any(
            p.exit_reason in (EXIT_REASON_TAKE_PROFIT_BROKER, "take_profit")
            for p in state.positions
            if p.closed
        )
        if tp_related and state.entry_enabled:
            state.entry_enabled = False
            state.halt_reason = "take_profit"
            state.halt_time = evaluated_at
    if closed_count:
        upsert_campaign(store, state)
    return closed_count


def _trade_history_min_date(entry_time: datetime) -> str:
    when = entry_time
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC).date().isoformat()


def _parse_close_timestamp(close_timestamp: str) -> datetime:
    when = datetime.fromisoformat(close_timestamp.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC)
