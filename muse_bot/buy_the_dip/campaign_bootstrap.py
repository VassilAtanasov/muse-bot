"""Create a new Buy the Dip campaign state (live and tests)."""

from __future__ import annotations

from datetime import UTC, datetime

from muse_bot.buy_the_dip.activation import campaign_identity
from muse_bot.buy_the_dip.config import BuyTheDipConfig, load_buy_the_dip_config
from muse_bot.buy_the_dip.rules import validate_prompt_tp
from muse_bot.buy_the_dip.state import CampaignState, entry_expires_at


def new_paper_campaign(
    *,
    phrase: str,
    symbol: str,
    activation_time: datetime,
    p0: float,
    start_amount_usd: float,
    tp_level: float,
    instrument_id: int | None = None,
    config: BuyTheDipConfig | None = None,
) -> CampaignState:
    _ = phrase
    cfg = config or load_buy_the_dip_config()
    validate_prompt_tp(tp_level=tp_level, p0=p0)
    when = (
        activation_time
        if activation_time.tzinfo
        else activation_time.replace(tzinfo=UTC)
    )
    state = CampaignState(
        campaign_id=campaign_identity(symbol, when),
        symbol=symbol,
        instrument_id=instrument_id,
        p0=p0,
        t0=when,
        entry_enabled=True,
        halt_reason=None,
        halt_time=None,
        tp_level=tp_level,
        tp_source="prompt",
        entry_expires_at=entry_expires_at(when, hours=cfg.entry_window_hours),
        start_amount_usd=start_amount_usd,
    )
    cfg.apply_to_state(state)
    return state


def activate_from_phrase(
    *,
    phrase: str,
    activation_time,
    p0: float,
    config: BuyTheDipConfig | None = None,
) -> CampaignState:
    from muse_bot.buy_the_dip.activation import parse_activation_phrase

    intent = parse_activation_phrase(phrase, activation_time)
    px = intent.start_at_price if intent.start_at_price is not None else p0
    return new_paper_campaign(
        phrase=phrase,
        symbol=intent.symbol,
        activation_time=intent.activation_time,
        p0=px,
        start_amount_usd=intent.start_amount_usd,
        tp_level=intent.tp_level,
        instrument_id=intent.instrument_id,
        config=config,
    )