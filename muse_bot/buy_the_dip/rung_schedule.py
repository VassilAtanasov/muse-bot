"""Compound down rung prices from P0."""

from __future__ import annotations

import math


def compound_down_levels(
    p0: float,
    *,
    down_step_pct: float,
    max_index: int = 60,
) -> tuple[float, ...]:
    """levels[0]=P0; levels[k]=P0 * (1 - step)^k for k>=1."""
    if p0 <= 0 or not math.isfinite(p0):
        raise ValueError("p0 must be positive and finite")
    if down_step_pct <= 0 or not math.isfinite(down_step_pct):
        raise ValueError("down_step_pct must be positive and finite")
    factor = 1.0 - down_step_pct / 100.0
    if factor <= 0:
        raise ValueError("down_step_pct too large")
    levels: list[float] = [float(p0)]
    for _ in range(max_index):
        levels.append(levels[-1] * factor)
    return tuple(levels)


def down_rung_level(p0: float, rung_index: int, *, down_step_pct: float) -> float:
    if rung_index < 1:
        raise ValueError("down rung_index starts at 1")
    return compound_down_levels(p0, down_step_pct=down_step_pct)[rung_index]
