"""WebSocket auth env resolution for eToro quote stream."""

from __future__ import annotations

import os

from muse_bot.etoro import BUY_THE_DIP_USER_KEY_ENV

DEFAULT_WS_USER_KEY_ENV = BUY_THE_DIP_USER_KEY_ENV
UTILITY_OVERRIDE_ENV = "ETORO_UTILITY_USER_KEY"
RETIRED_KEY_ENV = "ETORO_USER_KEY"


def resolve_ws_user_key_env(
    *,
    environ: dict[str, str] | None = None,
    config_override: str | None = None,
) -> str:
    """Pick user-key env var for WebSocket Authenticate (never ETORO_USER_KEY)."""
    source = dict(environ or os.environ)
    if RETIRED_KEY_ENV in source and source[RETIRED_KEY_ENV].strip():
        raise ValueError(
            f"{RETIRED_KEY_ENV} is retired; use {BUY_THE_DIP_USER_KEY_ENV} "
            f"or {UTILITY_OVERRIDE_ENV}"
        )
    if config_override and config_override.strip():
        name = config_override.strip()
        _reject_retired_name(name)
        return name
    if source.get(UTILITY_OVERRIDE_ENV, "").strip():
        return UTILITY_OVERRIDE_ENV
    return DEFAULT_WS_USER_KEY_ENV


def _reject_retired_name(name: str) -> None:
    upper = name.upper()
    if upper == RETIRED_KEY_ENV or upper.startswith("ETORO_USER_KEY_"):
        raise ValueError(
            f"WebSocket user key env must not be {name!r}; "
            f"use {BUY_THE_DIP_USER_KEY_ENV} or {UTILITY_OVERRIDE_ENV}"
        )