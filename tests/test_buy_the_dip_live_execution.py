"""Buy-the-dip live leg placement (mocked broker)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import httpx

from muse_bot.buy_the_dip.config import load_buy_the_dip_config
from muse_bot.buy_the_dip.constants import (
    EXIT_REASON_BROKER_TP_SKIP,
    RUNG_DOWN_BASE,
    RUNG_START,
)
from muse_bot.buy_the_dip.live import assess_live_activation
from muse_bot.buy_the_dip.live_execution import (
    leg_place_request_id,
    place_live_leg,
)
from muse_bot.buy_the_dip.live_reconcile import reconcile_live_campaign
from muse_bot.buy_the_dip.persistence import (
    leg_blocks_new_placement,
    upsert_campaign,
    upsert_leg_position,
)
from muse_bot.buy_the_dip.sizing import next_leg_exceeds_live_long_cap
from muse_bot.buy_the_dip.state import CampaignPosition
from muse_bot.etoro import EtoroClient, EtoroConfig
from muse_bot.storage import TradingStore
from tests.buy_the_dip_helpers import new_campaign_state


def _live_cfg():
    return replace(load_buy_the_dip_config(), enabled=True, live_enabled=True)


def test_place_live_leg_idempotent_when_already_linked(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    cfg = _live_cfg()
    when = datetime.now(UTC)
    state = new_campaign_state(p0=100.0, t0=when)
    state.live_mode = True
    state.instrument_id = 27
    pos = CampaignPosition(
        rung=RUNG_START,
        leg_index=1,
        notional_usd=500.0,
        entry_time=when,
        entry_price=100.0,
        size=5.0,
        leg_kind="start",
        broker_position_id=999001,
    )
    state.positions.append(pos)
    upsert_campaign(store, state)

    client = MagicMock(spec=EtoroClient)
    result = place_live_leg(
        store=store,
        client=client,
        state=state,
        position=pos,
        leverage=cfg.live_leverage,
        cfg=cfg,
        current_bid=100.0,
    )
    assert result.placed is False
    assert result.notes == ("already_linked",)
    client.place_market_order_by_amount.assert_not_called()


def test_place_live_leg_payload_includes_take_profit_rate(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []
    base = "https://public-api.etoro.com/api/v1"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "orderForOpen": {
                        "orderID": 10,
                        "positionID": 42,
                        "takeProfitRate": 1010.0,
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "clientPortfolio": {
                    "positions": [
                        {
                            "positionID": 42,
                            "instrumentID": 27,
                            "isBuy": True,
                            "openRate": 1000.0,
                            "amount": 500,
                        }
                    ]
                }
            },
        )

    client = EtoroClient(
        EtoroConfig(api_key="k", user_key="u"),
        http_client=httpx.Client(
            base_url=base,
            transport=httpx.MockTransport(handler),
        ),
    )
    store = TradingStore(tmp_path / "tp-place.sqlite")
    cfg = _live_cfg()
    when = datetime.now(UTC)
    state = new_campaign_state(p0=1000.0, tp_level=1010.0, t0=when)
    state.live_mode = True
    state.instrument_id = 27
    pos = CampaignPosition(
        rung=RUNG_START,
        leg_index=1,
        notional_usd=500.0,
        entry_time=when,
        entry_price=1000.0,
        size=0.5,
        leg_kind="start",
    )
    state.positions.append(pos)
    upsert_campaign(store, state)
    upsert_leg_position(store, state.campaign_id, pos)

    result = place_live_leg(
        store=store,
        client=client,
        state=state,
        position=pos,
        leverage=1,
        cfg=cfg,
        current_bid=999.0,
    )
    assert result.placed is True
    post = json.loads([r for r in requests if r.method == "POST"][0].content)
    assert post["TakeProfitRate"] == 1010.0
    assert post["IsBuy"] is True


def test_tp_skip_voids_leg_not_phantom_open(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "skip.sqlite")
    cfg = _live_cfg()
    when = datetime.now(UTC)
    state = new_campaign_state(p0=7000.0, tp_level=7003.0, t0=when)
    state.live_mode = True
    state.instrument_id = 27
    pos = CampaignPosition(
        rung=RUNG_START,
        leg_index=1,
        notional_usd=500.0,
        entry_time=when,
        entry_price=7000.0,
        size=0.07,
        leg_kind="start",
    )
    state.positions.append(pos)
    upsert_campaign(store, state)
    upsert_leg_position(store, state.campaign_id, pos)

    client = MagicMock(spec=EtoroClient)
    result = place_live_leg(
        store=store,
        client=client,
        state=state,
        position=pos,
        leverage=1,
        cfg=cfg,
        current_bid=7000.0,
    )
    assert result.placed is False
    assert pos.closed is True
    assert pos.exit_reason == EXIT_REASON_BROKER_TP_SKIP
    client.place_market_order_by_amount.assert_not_called()
    reconcile = reconcile_live_campaign(
        store, client, campaign_id=state.campaign_id, state=state
    )
    assert reconcile.ok is True


def test_repeat_rung_uses_distinct_leg_index_identity(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "repeat.sqlite")
    when = datetime.now(UTC)
    state = new_campaign_state(p0=100.0, t0=when)
    state.live_mode = True
    rung = RUNG_DOWN_BASE + 1
    leg1 = CampaignPosition(
        rung=rung,
        leg_index=2,
        notional_usd=500.0,
        entry_time=when,
        entry_price=99.0,
        size=5.0,
        leg_kind="down",
        closed=True,
        broker_position_id=100,
    )
    leg2 = CampaignPosition(
        rung=rung,
        leg_index=5,
        notional_usd=550.0,
        entry_time=when,
        entry_price=98.5,
        size=5.5,
        leg_kind="down_repeat",
    )
    state.positions.extend([leg1, leg2])
    upsert_campaign(store, state)
    for p in state.positions:
        upsert_leg_position(store, state.campaign_id, p)

    assert leg_blocks_new_placement(store, state.campaign_id, leg1.leg_index) is True
    assert leg_blocks_new_placement(store, state.campaign_id, leg2.leg_index) is False
    assert leg_place_request_id(state.campaign_id, 2) != leg_place_request_id(
        state.campaign_id, 5
    )


def test_live_long_cap_blocks_over_10k(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "cap.sqlite")
    when = datetime.now(UTC)
    state = new_campaign_state(p0=100.0, t0=when)
    state.live_mode = True
    state.positions.append(
        CampaignPosition(
            rung=RUNG_START,
            leg_index=1,
            notional_usd=9500.0,
            entry_time=when,
            entry_price=100.0,
            size=95.0,
            broker_position_id=1,
        )
    )
    upsert_campaign(store, state)
    upsert_leg_position(store, state.campaign_id, state.positions[0])
    assert next_leg_exceeds_live_long_cap(
        store, pending_notional_usd=600.0, max_open_long_notional_usd=10_000.0
    )


def test_assess_live_activation_default_off() -> None:
    cfg = load_buy_the_dip_config()
    decision = assess_live_activation(cfg)
    assert decision.allowed is False
    assert any("enabled" in r for r in decision.reasons)
    assert any("live_enabled" in r for r in decision.reasons)


def test_assess_live_activation_rejects_leverage_above_one() -> None:
    cfg = replace(
        load_buy_the_dip_config(),
        enabled=True,
        live_enabled=True,
        live_leverage=2,
    )
    decision = assess_live_activation(cfg)
    assert decision.allowed is False
    assert any("leverage must be 1" in r for r in decision.reasons)
