"""Buy-the-dip eToro account env: fail-closed, no ladder key fallback."""

from __future__ import annotations

import pytest

from muse_bot.etoro import (
    MissingCredentialsError,
    resolve_buy_the_dip_user_key,
    buy_the_dip_etoro_config_from_env,
    LADDER_USER_KEY_ENV,
    BUY_THE_DIP_USER_KEY_ENV,
    API_KEY_ENV,
)


def test_resolve_buy_the_dip_user_key_missing_fail_closed() -> None:
    with pytest.raises(MissingCredentialsError, match=BUY_THE_DIP_USER_KEY_ENV):
        resolve_buy_the_dip_user_key(
            {API_KEY_ENV: "api-key", LADDER_USER_KEY_ENV: "ladder-only"}
        )


def test_buy_the_dip_config_rejects_generic_user_key_only() -> None:
    with pytest.raises(MissingCredentialsError, match=BUY_THE_DIP_USER_KEY_ENV):
        buy_the_dip_etoro_config_from_env(
            {
                API_KEY_ENV: "api-key",
                "ETORO_USER_KEY": "generic-default",
            }
        )


def test_buy_the_dip_config_does_not_use_ladder_key() -> None:
    environ = {
        API_KEY_ENV: "api-key",
        LADDER_USER_KEY_ENV: "ladder-only",
        BUY_THE_DIP_USER_KEY_ENV: "btd-dedicated",
    }
    config = buy_the_dip_etoro_config_from_env(environ)
    assert config.user_key == "btd-dedicated"
