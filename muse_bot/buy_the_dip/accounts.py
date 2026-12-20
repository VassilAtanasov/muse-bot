"""Buy-the-Dip dedicated eToro book (no fallback to other user keys)."""

from __future__ import annotations

from collections.abc import Mapping

from muse_bot.etoro import EtoroClient, buy_the_dip_client_from_env
from muse_bot.buy_the_dip.constants import ACCOUNT_BUY_THE_DIP


def normalize_campaign_account(account: str | None) -> str:
    if account is None or not str(account).strip():
        return ACCOUNT_BUY_THE_DIP
    value = str(account).strip().lower()
    if value == ACCOUNT_BUY_THE_DIP:
        return ACCOUNT_BUY_THE_DIP
    raise ValueError(f"unknown buy-the-dip account {account!r}")


def client_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    http_client=None,
) -> EtoroClient:
    return buy_the_dip_client_from_env(environ, http_client=http_client)
