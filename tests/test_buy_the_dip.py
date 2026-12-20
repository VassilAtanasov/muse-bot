"""Buy-the-dip strategy rules and replay tests."""

from __future__ import annotations

from datetime import timedelta

import pytest

from muse_bot.buy_the_dip.activation import parse_activation_phrase
from muse_bot.buy_the_dip.bid_ask_engine import replay_campaign_bid_ask
from muse_bot.buy_the_dip.broker_take_profit import live_should_simulate_take_profit
from muse_bot.buy_the_dip.config import load_buy_the_dip_config
from muse_bot.buy_the_dip.constants import RUNG_START
from muse_bot.buy_the_dip.down_entry_reversal import bounce_reached
from muse_bot.buy_the_dip.persistence import load_campaign, upsert_campaign
from muse_bot.buy_the_dip.rung_schedule import compound_down_levels, down_rung_level
from muse_bot.buy_the_dip.rules import (
    effective_max_open_notional_usd,
    ensure_down_levels,
    process_entry_window_halt,
    validate_prompt_tp,
)
from muse_bot.buy_the_dip.state import CampaignPosition
from muse_bot.buy_the_dip.campaign_bootstrap import activate_from_phrase
from muse_bot.buy_the_dip.sizing import down_leg_notional_usd
from muse_bot.buy_the_dip.state import entry_expires_at
from muse_bot.storage import TradingStore
from tests.buy_the_dip_helpers import (
    SYNTHETIC_T0,
    btd_test_bar,
    down_level,
    encode_down,
    new_campaign_state,
    run_touch_bounce,
)


def test_config_defaults_fail_closed() -> None:
    cfg = load_buy_the_dip_config()
    assert cfg.enabled is False
    assert cfg.live_enabled is False
    assert cfg.notional_growth == pytest.approx(1.10)
    assert cfg.new_rung_cap_reserve_fraction == pytest.approx(0.50)
    assert cfg.entry_window_hours == pytest.approx(48.0)
    assert cfg.down_step_pct == pytest.approx(0.5)


def test_compound_half_percent_down_rungs() -> None:
    p0 = 10_000.0
    levels = compound_down_levels(p0, down_step_pct=0.5)
    assert levels[0] == p0
    assert levels[1] == pytest.approx(p0 * 0.995)
    assert levels[2] == pytest.approx(p0 * 0.995**2)
    assert down_rung_level(p0, 1, down_step_pct=0.5) == levels[1]


def test_down_sizing_from_growth_config() -> None:
    cfg = load_buy_the_dip_config()
    n1 = down_leg_notional_usd(500.0, 1, notional_growth=cfg.notional_growth)
    n2 = down_leg_notional_usd(500.0, 2, notional_growth=cfg.notional_growth)
    assert n1 == pytest.approx(550.0)
    assert n2 == pytest.approx(605.0)


def test_bounce_confirmation_boundary() -> None:
    low = 100.0
    assert bounce_reached(ask_high=100.05, low_ask=low, reversal_pct=0.05)
    assert not bounce_reached(ask_high=100.049, low_ask=low, reversal_pct=0.05)


def test_entry_window_48h_halts_new_legs() -> None:
    state = new_campaign_state()
    assert state.entry_expires_at == entry_expires_at(SYNTHETIC_T0, hours=48.0)
    process_entry_window_halt(state, SYNTHETIC_T0 + timedelta(hours=48, minutes=1))
    assert state.entry_enabled is False
    assert state.halt_reason == "entry_window"


def test_down_leg_arm_and_fill_no_up_step_buy() -> None:
    state = new_campaign_state(p0=1000.0, tp_level=1010.0)
    state, _ = replay_campaign_bid_ask(
        state,
        (
            btd_test_bar(
                SYNTHETIC_T0,
                bid_open=1000,
                bid_high=1000,
                bid_low=999,
                ask_open=1000.1,
            ),
        ),
        intrabar_path="open_high_low_close",
        max_open_notional_usd=50_000.0,
        down_leg_cap=10,
    )
    assert RUNG_START in state.consumed_rungs
    run_touch_bounce(
        state,
        when_touch=SYNTHETIC_T0 + timedelta(hours=1),
        rung_index=1,
        when_fill=SYNTHETIC_T0 + timedelta(hours=1, minutes=5),
    )
    down_legs = [p for p in state.positions if p.leg_kind == "down"]
    assert len(down_legs) == 1
    assert down_legs[0].entry_price >= down_level(state, 1) - 1e-9


def test_rearm_only_within_max_step_window() -> None:
    state = new_campaign_state(p0=1000.0, tp_level=2000.0)
    state.max_down_step_reached = 5
    state.rearm_window_rungs = 2
    state.down_levels = compound_down_levels(1000.0, down_step_pct=0.5)
    rung2 = encode_down(2)
    rung3 = encode_down(3)
    state.consumed_rungs.add(rung2)
    state.consumed_rungs.add(rung3)
    prior3 = state.down_levels[2]
    bar = btd_test_bar(
        SYNTHETIC_T0 + timedelta(hours=2),
        bid_open=prior3 - 1,
        bid_high=prior3 + 2,
        bid_low=prior3 - 1,
        ask_high=prior3 + 0.5,
        ask_low=prior3 - 0.5,
    )
    from muse_bot.buy_the_dip.down_entry_reversal import process_rearm_on_bar

    process_rearm_on_bar(state, bar, bar.timestamp)
    assert rung3 not in state.consumed_rungs
    assert rung2 in state.consumed_rungs


def test_broker_tp_not_simulated_in_live_mode() -> None:
    assert live_should_simulate_take_profit(True) is False
    assert live_should_simulate_take_profit(False) is True


def test_take_profit_on_bid_in_replay() -> None:
    state = new_campaign_state(p0=1000.0, tp_level=1005.0)
    bars = (
        btd_test_bar(
            SYNTHETIC_T0,
            bid_open=1000,
            bid_high=1000,
            bid_low=999,
            ask_open=1000.1,
        ),
        btd_test_bar(
            SYNTHETIC_T0 + timedelta(hours=1),
            bid_open=1004,
            bid_high=1006,
            bid_low=1003,
            ask_open=1004.1,
        ),
    )
    state, metrics = replay_campaign_bid_ask(
        state,
        bars,
        intrabar_path="open_high_low_close",
        max_open_notional_usd=50_000.0,
        live_mode=False,
    )
    assert state.halt_reason == "take_profit"
    assert metrics.open_count == 0
    assert metrics.realized_pnl > 0


def test_persistence_roundtrip(tmp_path) -> None:
    state = new_campaign_state()
    store = TradingStore(tmp_path / "btd.sqlite")
    upsert_campaign(store, state)
    loaded = load_campaign(store, state.campaign_id)
    assert loaded is not None
    assert loaded.p0 == state.p0
    assert loaded.tp_level == state.tp_level


def test_validate_tp_above_p0() -> None:
    validate_prompt_tp(tp_level=1010.0, p0=1000.0)
    with pytest.raises(ValueError):
        validate_prompt_tp(tp_level=999.0, p0=1000.0)


@pytest.mark.parametrize(
    ("phrase", "amount", "tp", "start_at"),
    [
        ("start new 1000 buy the dip SPX500 TP 7400", 1000.0, 7400.0, None),
        ("start 1000 buy the dip SPX500 TP 7400", 1000.0, 7400.0, None),
        (
            "start at 7300 new 1000 buy the dip SPX500 TP 7400",
            1000.0,
            7400.0,
            7300.0,
        ),
        (
            "start new 1000 at 7300 buy the dip SPX500 TP 7400",
            1000.0,
            7400.0,
            7300.0,
        ),
        (
            "START NEW 1000 BUY THE DIP spx500 TP 7400",
            1000.0,
            7400.0,
            None,
        ),
    ],
)
def test_parse_activation_phrase_variants(
    phrase: str, amount: float, tp: float, start_at: float | None
) -> None:
    intent = parse_activation_phrase(phrase, SYNTHETIC_T0)
    assert intent.start_amount_usd == amount
    assert intent.tp_level == tp
    assert intent.symbol == "SPX500"
    assert intent.start_at_price == start_at
    assert intent.instrument_id == 27


def test_activate_from_phrase_with_new_prefix() -> None:
    state = activate_from_phrase(
        phrase="start new 1000 buy the dip SPX500 TP 7400",
        activation_time=SYNTHETIC_T0,
        p0=7350.0,
    )
    assert state.start_amount_usd == 1000.0
    assert state.tp_level == 7400.0
    assert state.p0 == 7350.0


def test_effective_cap_repeat_vs_new_rung() -> None:
    cap = 10_000.0
    repeat_cap = effective_max_open_notional_usd(
        max_open_notional_usd=cap,
        leg_kind="down_repeat",
        new_rung_cap_reserve_fraction=0.50,
    )
    new_cap = effective_max_open_notional_usd(
        max_open_notional_usd=cap,
        leg_kind="down",
        new_rung_cap_reserve_fraction=0.50,
    )
    assert repeat_cap == pytest.approx(5_000.0)
    assert new_cap == pytest.approx(10_000.0)


def test_repeat_fill_blocked_above_half_cap_while_new_deeper_uses_full_cap() -> None:
    from muse_bot.buy_the_dip.down_entry_reversal import _arm_down_index
    from muse_bot.buy_the_dip.rules import process_ask_entry_bar

    state = new_campaign_state(p0=1000.0, tp_level=2000.0)
    ensure_down_levels(state)
    state.new_rung_cap_reserve_fraction = 0.50
    rung1 = encode_down(1)
    state.ever_filled_down_rungs.add(rung1)
    state.consumed_rungs.discard(rung1)
    state.positions.append(
        CampaignPosition(
            rung=0,
            leg_index=1,
            notional_usd=4_900.0,
            entry_time=SYNTHETIC_T0,
            entry_price=1000.0,
            size=4.9,
            leg_kind="start",
        )
    )
    state.next_leg_index = 2
    _arm_down_index(
        state,
        down_index=1,
        when=SYNTHETIC_T0 + timedelta(hours=1),
        touch_low=990.0,
        notional=600.0,
    )
    assert state.down_armed_leg_kind == "down_repeat"
    bounced = btd_test_bar(
        SYNTHETIC_T0 + timedelta(hours=1, minutes=5),
        bid_open=995,
        bid_high=996,
        bid_low=989,
        ask_low=989,
        ask_high=996,
    )
    process_ask_entry_bar(
        state,
        bounced,
        bounced.timestamp,
        max_open_notional_usd=10_000.0,
        min_leg_notional_usd=None,
        down_leg_cap=10,
    )
    repeat_positions = [p for p in state.positions if p.leg_kind == "down_repeat"]
    assert len(repeat_positions) == 0
    assert state.entry_enabled is True

    # fresh deeper rung 2 may still arm toward full cap
    state.positions.append(
        CampaignPosition(
            rung=encode_down(1),
            leg_index=2,
            notional_usd=4_000.0,
            entry_time=SYNTHETIC_T0,
            entry_price=995.0,
            size=4.0,
            leg_kind="down",
        )
    )
    state.ever_filled_down_rungs.add(encode_down(1))
    state.consumed_rungs.add(encode_down(1))
    state.max_down_step_reached = 1
    level2 = down_level(state, 2)
    touch2 = btd_test_bar(
        SYNTHETIC_T0 + timedelta(hours=2),
        bid_open=level2 + 0.5,
        bid_high=level2 + 0.5,
        bid_low=level2 - 0.01,
        ask_low=level2 - 0.01,
        ask_high=level2 + 0.1,
    )
    process_ask_entry_bar(
        state,
        touch2,
        touch2.timestamp,
        max_open_notional_usd=10_000.0,
        min_leg_notional_usd=None,
        down_leg_cap=10,
    )
    assert state.down_armed_rung == encode_down(2)
    assert state.down_armed_leg_kind == "down"


def test_repeat_fill_tags_leg_kind_down_repeat() -> None:
    from muse_bot.buy_the_dip.down_entry_reversal import _arm_down_index, _fill_armed

    state = new_campaign_state(p0=1000.0, tp_level=2000.0)
    ensure_down_levels(state)
    rung1 = encode_down(1)
    state.ever_filled_down_rungs.add(rung1)
    _arm_down_index(
        state,
        down_index=1,
        when=SYNTHETIC_T0,
        touch_low=990.0,
        notional=500.0,
    )
    assert state.down_armed_leg_kind == "down_repeat"
    _fill_armed(state, when=SYNTHETIC_T0 + timedelta(minutes=1), fill_ask=995.0)
    assert any(p.leg_kind == "down_repeat" for p in state.positions)


def test_activate_from_phrase_start_at_overrides_p0() -> None:
    state = activate_from_phrase(
        phrase="start at 7300 new 1000 buy the dip SPX500 TP 7400",
        activation_time=SYNTHETIC_T0,
        p0=7350.0,
    )
    assert state.p0 == 7300.0
