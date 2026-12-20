"""In-memory buy-the-dip campaign state."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from muse_bot.buy_the_dip.constants import (
    ACCOUNT_BUY_THE_DIP,
    DEFAULT_NEW_RUNG_CAP_RESERVE_FRACTION,
    DEFAULT_NOTIONAL_GROWTH,
    ENTRY_WINDOW_HOURS,
)


@dataclass(frozen=True)
class DownLegEventRecord:
    when: datetime
    rung: int
    event: str
    reason: str | None = None
    level: float | None = None
    low_ask: float | None = None
    fill_price: float | None = None


@dataclass
class CampaignPosition:
    rung: int
    leg_index: int
    notional_usd: float
    entry_time: datetime
    entry_price: float
    size: float
    closed: bool = False
    exit_time: datetime | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    leg_kind: str = "start"
    broker_position_id: int | None = None
    broker_order_id: int | None = None
    broker_unresolved: bool = False
    place_request_id: str | None = None
    place_pending: bool = False


@dataclass
class CampaignState:
    campaign_id: str
    symbol: str
    instrument_id: int | None
    p0: float
    t0: datetime
    entry_enabled: bool
    halt_reason: str | None
    halt_time: datetime | None
    tp_level: float
    tp_source: str
    entry_expires_at: datetime
    start_amount_usd: float
    positions: list[CampaignPosition] = field(default_factory=list)
    consumed_rungs: set[int] = field(default_factory=set)
    next_leg_index: int = 1
    spread_half: float = 0.0
    live_mode: bool = False
    account: str = ACCOUNT_BUY_THE_DIP
    down_levels: tuple[float, ...] | None = None
    max_down_step_reached: int = 0
    down_armed_rung: int | None = None
    down_armed_level: float | None = None
    down_armed_low_ask: float | None = None
    down_armed_notional_usd: float | None = None
    down_armed_at: datetime | None = None
    down_armed_leg_kind: str | None = None
    down_leg_event_log: list[DownLegEventRecord] = field(default_factory=list)
    ever_filled_down_rungs: set[int] = field(default_factory=set)
    notional_growth: float = DEFAULT_NOTIONAL_GROWTH
    down_step_pct: float = 0.5
    down_entry_reversal_pct: float = 0.05
    rearm_window_rungs: int = 2
    new_rung_cap_reserve_fraction: float = DEFAULT_NEW_RUNG_CAP_RESERVE_FRACTION

    def open_positions(self) -> list[CampaignPosition]:
        return [p for p in self.positions if not p.closed]

    def is_active(self) -> bool:
        if self.open_positions():
            return True
        return self.entry_enabled


def entry_expires_at(t0: datetime, *, hours: float = ENTRY_WINDOW_HOURS) -> datetime:
    base = t0 if t0.tzinfo else t0.replace(tzinfo=UTC)
    return base + timedelta(hours=hours)
