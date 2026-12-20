"""Live activation gate and readiness checks."""

from __future__ import annotations

from dataclasses import dataclass

from muse_bot.buy_the_dip.config import BuyTheDipConfig


@dataclass(frozen=True)
class LiveActivationDecision:
    allowed: bool
    reasons: tuple[str, ...]


def assess_live_activation(config: BuyTheDipConfig) -> LiveActivationDecision:
    reasons = list(config.live_fail_closed_reasons())
    return LiveActivationDecision(allowed=not reasons, reasons=tuple(reasons))
