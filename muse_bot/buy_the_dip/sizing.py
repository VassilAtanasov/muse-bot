"""Leg notional for long buy-the-dip campaigns."""

from __future__ import annotations

import math

from muse_bot.buy_the_dip.constants import DEFAULT_NOTIONAL_GROWTH


def apply_min_leg_notional_usd(
    notional_usd: float, min_leg_notional_usd: float
) -> float:
    if min_leg_notional_usd <= 0 or not math.isfinite(min_leg_notional_usd):
        return notional_usd
    if not math.isfinite(notional_usd) or notional_usd <= 0:
        raise ValueError("notional_usd must be positive")
    return max(notional_usd, min_leg_notional_usd)


def down_leg_notional_usd(
    start_amount_usd: float,
    down_index: int,
    *,
    notional_growth: float = DEFAULT_NOTIONAL_GROWTH,
) -> float:
    """Notional for down step k: base × growth^k (k=1 first down leg)."""
    if down_index < 1:
        raise ValueError("down_index starts at 1")
    if start_amount_usd <= 0 or not math.isfinite(start_amount_usd):
        raise ValueError("start_amount_usd must be positive")
    if not math.isfinite(notional_growth) or notional_growth < 1:
        raise ValueError("notional_growth must be finite and >= 1")
    return start_amount_usd * (notional_growth**down_index)


def leg_units_for_notional(notional_usd: float, fill_price: float) -> float:
    if notional_usd <= 0 or fill_price <= 0:
        raise ValueError("notional and fill_price must be positive")
    return notional_usd / fill_price


def open_long_notional_usd(positions) -> float:
    return sum(
        float(p.notional_usd) for p in positions if not getattr(p, "closed", False)
    )


def next_leg_exceeds_live_long_cap(
    store,
    *,
    pending_notional_usd: float,
    max_open_long_notional_usd: float,
    account: str | None = None,
) -> bool:
    from muse_bot.buy_the_dip.persistence import total_open_live_long_notional_usd

    total = total_open_live_long_notional_usd(store, account=account)
    return total + pending_notional_usd > max_open_long_notional_usd + 1e-9
