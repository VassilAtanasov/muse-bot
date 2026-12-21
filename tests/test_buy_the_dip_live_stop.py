"""Stop CLI, supersede-on-start, and live minimum leg notional."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from muse_bot.buy_the_dip.campaign_halt import leg_is_unplaced_pending
from muse_bot.buy_the_dip.config import load_buy_the_dip_config
from muse_bot.buy_the_dip.constants import (
    HALT_MANUAL_STOP,
    HALT_SUPERSEDED,
    RUNG_START,
)
from muse_bot.buy_the_dip.live_ops import start_live_campaign, stop_live_campaigns
from muse_bot.buy_the_dip.persistence import (
    load_campaign,
    upsert_campaign,
)
from muse_bot.buy_the_dip.state import CampaignPosition
from muse_bot.cli import main
from muse_bot.etoro import EtoroClient
from muse_bot.storage import StoredRate, TradingStore
from tests.buy_the_dip_helpers import new_campaign_state, SYNTHETIC_T0


def _live_cfg():
    return replace(load_buy_the_dip_config(), enabled=True, live_enabled=True)


def _seed_quote(store: TradingStore, when: datetime) -> None:
    ts = when.astimezone(UTC).isoformat()
    store.insert_stream_rate(
        StoredRate(
            instrument_id=27,
            timestamp=ts,
            bid=6900.0,
            ask=6900.1,
        ),
        fetched_at=ts,
    )


def _mock_etoro_client() -> MagicMock:
    client = MagicMock(spec=EtoroClient)
    client.resolve_instrument.return_value = {"instrumentId": 27}
    client.list_open_broker_positions.return_value = ()
    client.list_open_position_ids.return_value = frozenset()
    return client


def _arm_live_campaign(
    store: TradingStore,
    *,
    symbol: str = "SPX500",
    campaign_id: str | None = None,
    entry_enabled: bool = True,
) -> str:
    state = new_campaign_state(p0=6900.0, tp_level=7000.0, t0=SYNTHETIC_T0)
    state.live_mode = True
    state.symbol = symbol
    state.instrument_id = 27
    state.entry_enabled = entry_enabled
    if campaign_id is not None:
        state.campaign_id = campaign_id
    upsert_campaign(store, state)
    return state.campaign_id


def test_default_live_min_leg_notional_is_100() -> None:
    cfg = load_buy_the_dip_config()
    assert cfg.live_min_leg_notional_usd == 100.0


def test_start_rejects_below_min_leg_notional(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    cfg = _live_cfg()
    with pytest.raises(ValueError, match="below live minimum"):
        start_live_campaign(
            store=store,
            cfg=cfg,
            environ={},
            phrase="start 50 buy the dip SPX500 TP 7000",
            client=_mock_etoro_client(),
            run_initial_tick=False,
        )


def test_start_accepts_100_usd_at_gate_before_quote(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    cfg = _live_cfg()
    with pytest.raises(ValueError, match="stale_or_missing_quote"):
        start_live_campaign(
            store=store,
            cfg=cfg,
            environ={},
            phrase="start 100 buy the dip SPX500 TP 7000",
            client=_mock_etoro_client(),
            run_initial_tick=False,
        )


def test_stop_halts_all_active_campaigns(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    id_a = _arm_live_campaign(store, campaign_id="camp-a")
    id_b = _arm_live_campaign(store, campaign_id="camp-b", symbol="NAS100")

    out = stop_live_campaigns(store=store)
    assert "Stopped campaigns:" in out
    assert id_a in out
    assert id_b in out

    for cid in (id_a, id_b):
        loaded = load_campaign(store, cid)
        assert loaded is not None
        assert loaded.entry_enabled is False
        assert loaded.halt_reason == HALT_MANUAL_STOP
        assert loaded.halt_time is not None


def test_stop_no_active_campaigns(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    _arm_live_campaign(store, campaign_id="done", entry_enabled=False)
    assert stop_live_campaigns(store=store) == "no active campaigns to stop"


def test_stop_by_campaign_id(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    keep = _arm_live_campaign(store, campaign_id="keep")
    stop_id = _arm_live_campaign(store, campaign_id="stop-me")

    out = stop_live_campaigns(store=store, campaign_id=stop_id)
    assert stop_id in out
    assert keep not in out
    assert load_campaign(store, keep).entry_enabled is True
    assert load_campaign(store, stop_id).entry_enabled is False


def test_stop_by_symbol(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    spx = _arm_live_campaign(store, campaign_id="spx", symbol="SPX500")
    other = _arm_live_campaign(store, campaign_id="other", symbol="NAS100")

    out = stop_live_campaigns(store=store, symbol="SPX500")
    assert spx in out
    assert other not in out
    assert load_campaign(store, other).entry_enabled is True


def test_stop_preserves_placed_broker_positions(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    when = SYNTHETIC_T0
    state = new_campaign_state(t0=when)
    state.live_mode = True
    state.instrument_id = 27
    state.positions.append(
        CampaignPosition(
            rung=RUNG_START,
            leg_index=1,
            notional_usd=500.0,
            entry_time=when,
            entry_price=6900.0,
            size=0.07,
            leg_kind="start",
            broker_position_id=4242,
        )
    )
    upsert_campaign(store, state)

    out = stop_live_campaigns(store=store)
    assert "open_positions_tracked=1" in out
    loaded = load_campaign(store, state.campaign_id)
    assert len(loaded.positions) == 1
    assert loaded.positions[0].broker_position_id == 4242


def test_stop_drops_unplaced_pending_legs(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    when = SYNTHETIC_T0
    state = new_campaign_state(t0=when)
    state.live_mode = True
    state.instrument_id = 27
    state.consumed_rungs.add(RUNG_START)
    state.positions.append(
        CampaignPosition(
            rung=RUNG_START,
            leg_index=1,
            notional_usd=100.0,
            entry_time=when,
            entry_price=6900.0,
            size=0.014,
            leg_kind="start",
            place_pending=True,
        )
    )
    upsert_campaign(store, state)

    stop_live_campaigns(store=store)
    loaded = load_campaign(store, state.campaign_id)
    assert loaded.positions == []
    assert RUNG_START not in loaded.consumed_rungs


def test_stop_does_not_drop_leg_with_broker_order_id(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    when = SYNTHETIC_T0
    state = new_campaign_state(t0=when)
    state.live_mode = True
    pos = CampaignPosition(
        rung=RUNG_START,
        leg_index=1,
        notional_usd=100.0,
        entry_time=when,
        entry_price=6900.0,
        size=0.014,
        leg_kind="start",
        place_pending=True,
        broker_order_id=99,
    )
    state.positions.append(pos)
    upsert_campaign(store, state)

    stop_live_campaigns(store=store)
    loaded = load_campaign(store, state.campaign_id)
    assert len(loaded.positions) == 1
    assert loaded.positions[0].broker_order_id == 99


def test_cli_stop_without_live_enabled(tmp_path: Path, capsys) -> None:
    store_path = tmp_path / "t.sqlite"
    store = TradingStore(store_path)
    _arm_live_campaign(store, campaign_id="x")
    cfg_path = tmp_path / "buy-the-dip.toml"
    cfg_path.write_text(
        "[campaign]\nenabled = false\n[live]\nlive_enabled = false\n",
        encoding="utf-8",
    )

    rc = main(
        [
            "--db-path",
            str(store_path),
            "--config",
            str(cfg_path),
            "stop",
        ]
    )
    assert rc == 0
    assert "Stopped campaigns:" in capsys.readouterr().out
    assert load_campaign(store, "x").halt_reason == HALT_MANUAL_STOP


def test_start_supersedes_other_symbol_campaigns(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    when = datetime.now(UTC)
    _seed_quote(store, when)
    other_id = _arm_live_campaign(store, campaign_id="other-sym", symbol="NAS100")
    cfg = _live_cfg()

    out = start_live_campaign(
        store=store,
        cfg=cfg,
        environ={},
        phrase="start 100 buy the dip SPX500 TP 7000",
        activation_time=when,
        client=_mock_etoro_client(),
        run_initial_tick=False,
    )
    assert "Superseded campaigns:" in out
    assert other_id in out
    prior = load_campaign(store, other_id)
    assert prior.entry_enabled is False
    assert prior.halt_reason == HALT_SUPERSEDED


def test_start_rollback_restores_all_superseded_on_failure(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "t.sqlite")
    when = datetime.now(UTC)
    _seed_quote(store, when)
    prior_id = _arm_live_campaign(store, campaign_id="prior", symbol="NAS100")
    cfg = _live_cfg()

    with patch(
        "muse_bot.buy_the_dip.live_ops.apply_live_start_transaction",
        side_effect=RuntimeError("commit failed"),
    ):
        with pytest.raises(RuntimeError, match="commit failed"):
            start_live_campaign(
                store=store,
                cfg=cfg,
                environ={},
                phrase="start 100 buy the dip SPX500 TP 7000",
                activation_time=when,
                client=_mock_etoro_client(),
                run_initial_tick=False,
            )

    restored = load_campaign(store, prior_id)
    assert restored.entry_enabled is True
    assert restored.halt_reason is None


def test_leg_is_unplaced_pending_respects_broker_ids() -> None:
    when = SYNTHETIC_T0
    pending = CampaignPosition(
        rung=1,
        leg_index=1,
        notional_usd=100.0,
        entry_time=when,
        entry_price=1.0,
        size=1.0,
        place_pending=True,
    )
    assert leg_is_unplaced_pending(pending) is True
    pending.broker_order_id = 1
    assert leg_is_unplaced_pending(pending) is False