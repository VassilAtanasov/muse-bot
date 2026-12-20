"""Load buy-the-dip TOML configuration."""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass
from pathlib import Path

from muse_bot.buy_the_dip.constants import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_DOWN_ENTRY_REVERSAL_PCT,
    DEFAULT_DOWN_LEG_CAP,
    DEFAULT_DOWN_STEP_PCT,
    DEFAULT_ENTRY_WINDOW_HOURS,
    DEFAULT_LIVE_LEVERAGE,
    DEFAULT_LIVE_MAX_OPEN_LONG_NOTIONAL_USD,
    DEFAULT_LIVE_MIN_LEG_NOTIONAL_USD,
    DEFAULT_LIVE_ORDER_LOOKUP_DELAY_SECONDS,
    DEFAULT_LIVE_ORDER_RESOLVE_DEADLINE_SECONDS,
    DEFAULT_LIVE_PORTFOLIO_NAME,
    DEFAULT_NEW_RUNG_CAP_RESERVE_FRACTION,
    DEFAULT_NOTIONAL_GROWTH,
    DEFAULT_REARM_WINDOW_RUNGS,
    GAP_POLICY_FILL_ALL_TOUCHED,
    INTRABAR_PATH_OHLC,
    KNOWN_GAP_POLICIES,
    KNOWN_INTRABAR_PATHS,
)


@dataclass(frozen=True)
class BuyTheDipPolicies:
    intrabar_path: str
    gap_policy: str
    entry_side: str
    exit_side: str


@dataclass(frozen=True)
class BuyTheDipConfig:
    enabled: bool
    interval: str
    spread_ticks: float
    phrase_prefix: str
    entry_window_hours: float
    down_step_pct: float
    notional_growth: float
    down_entry_reversal_pct: float
    down_leg_cap: int
    rearm_window_rungs: int
    new_rung_cap_reserve_fraction: float
    policies: BuyTheDipPolicies
    research_leg_notional_base_usd: float
    live_enabled: bool
    live_leverage: int
    live_min_leg_notional_usd: float
    live_max_open_long_notional_usd: float
    live_broker_take_profit: bool
    live_portfolio_name: str
    live_order_resolve_deadline_seconds: float
    live_order_lookup_delay_seconds: float

    def apply_to_state(self, state) -> None:
        state.down_step_pct = self.down_step_pct
        state.notional_growth = self.notional_growth
        state.down_entry_reversal_pct = self.down_entry_reversal_pct
        state.rearm_window_rungs = self.rearm_window_rungs
        state.new_rung_cap_reserve_fraction = self.new_rung_cap_reserve_fraction

    def live_fail_closed_reasons(self) -> tuple[str, ...]:
        reasons: list[str] = []
        if not self.enabled:
            reasons.append("campaign.enabled is false")
        if not self.live_enabled:
            reasons.append("live.live_enabled is false")
        if self.live_leverage < 1:
            reasons.append("live.leverage must be >= 1")
        if self.live_leverage != 1:
            reasons.append(
                "live.leverage must be 1 for buy-the-dip ($10k cap is on margin amount)"
            )
        if self.live_max_open_long_notional_usd <= 0:
            reasons.append("live.max_open_long_notional_usd must be positive")
        if (
            not math.isfinite(self.live_min_leg_notional_usd)
            or self.live_min_leg_notional_usd <= 0
        ):
            reasons.append("live.min_leg_notional_usd must be positive")
        if not self.live_portfolio_name.strip():
            reasons.append("live.portfolio_name unset")
        return tuple(reasons)


def load_buy_the_dip_config(path: Path | None = None) -> BuyTheDipConfig:
    config_path = path or DEFAULT_CONFIG_PATH
    raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    campaign = raw.get("campaign", {})
    dip = raw.get("dip", {})
    policies_raw = raw.get("policies", {})
    research = raw.get("research", {}).get("sizing", {})
    live = raw.get("live", {})
    activation = raw.get("activation", {})

    intrabar = str(policies_raw.get("intrabar_path", INTRABAR_PATH_OHLC))
    gap = str(policies_raw.get("gap_policy", GAP_POLICY_FILL_ALL_TOUCHED))
    if intrabar not in KNOWN_INTRABAR_PATHS:
        raise ValueError(f"unknown intrabar_path {intrabar!r}")
    if gap not in KNOWN_GAP_POLICIES:
        raise ValueError(f"unknown gap_policy {gap!r}")

    notional_growth = float(dip.get("notional_growth", DEFAULT_NOTIONAL_GROWTH))
    if notional_growth < 1:
        raise ValueError("dip.notional_growth must be >= 1")

    reserve_fraction = float(
        dip.get("new_rung_cap_reserve_fraction", DEFAULT_NEW_RUNG_CAP_RESERVE_FRACTION)
    )
    if (
        not math.isfinite(reserve_fraction)
        or reserve_fraction <= 0
        or reserve_fraction >= 1
    ):
        raise ValueError("dip.new_rung_cap_reserve_fraction must be in (0, 1)")

    return BuyTheDipConfig(
        enabled=bool(campaign.get("enabled", False)),
        interval=str(campaign.get("interval", "OneMinute")),
        spread_ticks=float(campaign.get("spread_ticks", 0.0)),
        phrase_prefix=str(activation.get("phrase_prefix", "start buy the dip")),
        entry_window_hours=float(
            campaign.get("entry_window_hours", DEFAULT_ENTRY_WINDOW_HOURS)
        ),
        down_step_pct=float(dip.get("down_step_pct", DEFAULT_DOWN_STEP_PCT)),
        notional_growth=notional_growth,
        down_entry_reversal_pct=float(
            dip.get("down_entry_reversal_pct", DEFAULT_DOWN_ENTRY_REVERSAL_PCT)
        ),
        down_leg_cap=int(dip.get("down_leg_cap", DEFAULT_DOWN_LEG_CAP)),
        rearm_window_rungs=int(
            dip.get("rearm_window_rungs", DEFAULT_REARM_WINDOW_RUNGS)
        ),
        new_rung_cap_reserve_fraction=reserve_fraction,
        policies=BuyTheDipPolicies(
            intrabar_path=intrabar,
            gap_policy=gap,
            entry_side=str(policies_raw.get("entry_side", "ask")),
            exit_side=str(policies_raw.get("exit_side", "bid")),
        ),
        research_leg_notional_base_usd=float(
            research.get("leg_notional_base_usd", 500.0)
        ),
        live_enabled=bool(live.get("live_enabled", False)),
        live_leverage=int(live.get("leverage", DEFAULT_LIVE_LEVERAGE)),
        live_min_leg_notional_usd=float(
            live.get("min_leg_notional_usd", DEFAULT_LIVE_MIN_LEG_NOTIONAL_USD)
        ),
        live_max_open_long_notional_usd=float(
            live.get(
                "max_open_long_notional_usd",
                DEFAULT_LIVE_MAX_OPEN_LONG_NOTIONAL_USD,
            )
        ),
        live_broker_take_profit=bool(live.get("broker_take_profit", True)),
        live_portfolio_name=str(
            live.get("portfolio_name", DEFAULT_LIVE_PORTFOLIO_NAME)
        ),
        live_order_resolve_deadline_seconds=float(
            live.get(
                "order_resolve_deadline_seconds",
                DEFAULT_LIVE_ORDER_RESOLVE_DEADLINE_SECONDS,
            )
        ),
        live_order_lookup_delay_seconds=float(
            live.get(
                "order_lookup_delay_seconds",
                DEFAULT_LIVE_ORDER_LOOKUP_DELAY_SECONDS,
            )
        ),
    )
