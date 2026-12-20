"""Read-only buy-the-dip portfolio inspection (no orders)."""

from __future__ import annotations

from collections.abc import Mapping

from muse_bot.buy_the_dip.accounts import client_from_env
from muse_bot.buy_the_dip.config import BuyTheDipConfig
from muse_bot.buy_the_dip.live import assess_live_activation
from muse_bot.etoro import (
    EtoroClient,
    PortfolioNotFoundError,
    buy_the_dip_error_message,
    buy_the_dip_etoro_config_from_env,
    format_account_portfolio,
)


def format_live_portfolio_check(
    client: EtoroClient,
    *,
    cfg: BuyTheDipConfig,
) -> str:
    config_name = client._config.target_portfolio_name  # noqa: SLF001
    portfolio_label = f"{config_name} (from config)"
    try:
        agent = client.find_agent_portfolio(config_name)
        agent_name = (
            agent.get("name")
            or agent.get("agentPortfolioName")
            or agent.get("subPortfolioName")
            or agent.get("displayName")
        )
        if isinstance(agent_name, str) and agent_name.strip():
            portfolio_label = f"{agent_name.strip()} (verified via broker)"
    except PortfolioNotFoundError:
        portfolio_label = (
            f"{config_name} (from config; broker agent portfolio name not confirmed)"
        )
    except Exception:
        portfolio_label = f"{config_name} (from config)"

    portfolio = client.get_account_portfolio()
    lines = [
        f"Buy-the-dip portfolio: {portfolio_label}",
        format_account_portfolio(portfolio),
        "",
        "Open long positions:",
    ]
    longs = [p for p in client.list_open_broker_positions() if p.is_buy]
    if not longs:
        lines.append("  (none)")
    else:
        for pos in longs:
            lines.append(
                f"  position_id={pos.position_id} instrument_id={pos.instrument_id} "
                f"amount={pos.amount} open_rate={pos.open_rate}"
            )
    lines.append("")
    decision = assess_live_activation(cfg)
    lines.append(f"live_enabled (config): {cfg.live_enabled}")
    lines.append(f"allowed={decision.allowed}")
    for reason in decision.reasons:
        lines.append(f"  - {reason}")
    lines.append(f"max_open_long_notional_usd: {cfg.live_max_open_long_notional_usd:g}")
    return "\n".join(lines)


def run_live_check(
    *,
    cfg: BuyTheDipConfig,
    environ: Mapping[str, str],
    client: EtoroClient | None = None,
) -> str:
    try:
        buy_the_dip_etoro_config_from_env(environ)
        dip_client = client or client_from_env(environ)
        return format_live_portfolio_check(dip_client, cfg=cfg)
    except Exception as exc:
        return (
            f"Buy-the-dip portfolio: error ({buy_the_dip_error_message(exc, environ)})"
        )
