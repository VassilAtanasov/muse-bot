"""Read-only eToro API helpers for the TradingBot CLI."""

from __future__ import annotations

import json
import os
import random
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

DEFAULT_BASE_URL = "https://public-api.etoro.com/api/v1"
V2_BASE_URL = "https://public-api.etoro.com/api/v2"
ETORO_MAX_CANDLES_PER_REQUEST = 1000
AGENT_PORTFOLIOS_PATH = "/agent-portfolios"
ACCOUNT_PNL_PATH = "/trading/info/real/pnl"
ORDER_LOOKUP_PATH = "/trading/info/orders:lookup"
MARKET_OPEN_BY_AMOUNT_PATH = "/trading/execution/market-open-orders/by-amount"
DEFAULT_ORDER_LOOKUP_ATTEMPTS = 3
DEFAULT_ORDER_LOOKUP_DELAY_SECONDS = 0.45
DEFAULT_RESOLUTION_DEADLINE_SECONDS = 5.0
DEFAULT_ORDER_LOOKUP_TIMEOUT_SECONDS = 2.0
DEFAULT_LIVE_LADDER_ORDER_RESOLVE_DEADLINE_SECONDS = 12.0
DEFAULT_READ_TIMEOUT_SECONDS = 15.0
DEFAULT_READ_MAX_ATTEMPTS = 3
DEFAULT_READ_RETRY_BASE_DELAY_SECONDS = 0.5
_RETRYABLE_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
MARKET_CLOSE_POSITION_PATH = (
    "/trading/execution/market-close-orders/positions/{position_id}"
)
MARKET_DATA_SEARCH_PATH = "/market-data/search"
MARKET_DATA_RATES_PATH = "/market-data/instruments/rates"
TRADE_HISTORY_PATH = "/trading/info/trade/history"
DEFAULT_TRADE_HISTORY_PAGE_SIZE = 100
MAX_TRADE_HISTORY_PAGES = 20
TARGET_PORTFOLIO_NAME = "Real port1"
TARGET_PORTFOLIO_NAME_ENV = "ETORO_TARGET_PORTFOLIO_NAME"
API_KEY_ENV = "ETORO_API_KEY"
UTILITY_USER_KEY_ENV = "ETORO_UTILITY_USER_KEY"
LONG_TREND_USER_KEY_ENV = "ETORO_LONG_TREND_USER_KEY"
SPIKE_USER_KEY_ENV = "ETORO_SPIKE_USER_KEY"
LADDER_USER_KEY_ENV = "ETORO_USER_KEY_LADDER"
DEFAULT_LADDER_PORTFOLIO_NAME = "Ladder-LCTBCSDNC"
LADDER_PORTFOLIO_NAME_ENV = "ETORO_LADDER_PORTFOLIO_NAME"
BUY_THE_DIP_USER_KEY_ENV = "ETORO_BUY_THE_DIP_USER_KEY"
DEFAULT_BUY_THE_DIP_PORTFOLIO_NAME = "Buy th Dip-WOIJX"
BUY_THE_DIP_PORTFOLIO_NAME_ENV = "ETORO_BUY_THE_DIP_PORTFOLIO_NAME"
LIVE_BOOK_USER_KEY_ENVS = {
    "trend": LONG_TREND_USER_KEY_ENV,
    "spike_explore": SPIKE_USER_KEY_ENV,
}


class TradingBotError(Exception):
    """Base error for readable CLI failures."""


class MissingCredentialsError(TradingBotError):
    """Raised when required eToro credentials are not configured."""


class EtoroApiError(TradingBotError):
    """Raised when eToro cannot return portfolio data."""


class PortfolioNotFoundError(TradingBotError):
    """Raised when the target portfolio is absent from the API response."""


@dataclass(frozen=True)
class EtoroConfig:
    """Configuration needed for read-only eToro API requests."""

    api_key: str
    user_key: str
    base_url: str = DEFAULT_BASE_URL
    target_portfolio_name: str = TARGET_PORTFOLIO_NAME

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> EtoroConfig:
        """Load required eToro credentials from environment variables."""
        source = _load_environ(environ)
        api_key = source.get(API_KEY_ENV, "").strip()
        user_key = source.get(UTILITY_USER_KEY_ENV, "").strip()
        target_portfolio_name = (
            source.get(TARGET_PORTFOLIO_NAME_ENV, "").strip() or TARGET_PORTFOLIO_NAME
        )

        missing = []
        if not api_key:
            missing.append(API_KEY_ENV)
        if not user_key:
            missing.append(UTILITY_USER_KEY_ENV)
        if missing:
            names = ", ".join(missing)
            raise MissingCredentialsError(f"Missing required environment: {names}")

        return cls(
            api_key=api_key,
            user_key=user_key,
            target_portfolio_name=target_portfolio_name,
        )

    def with_user_key(self, user_key: str) -> EtoroConfig:
        """Return a copy that uses a different user key."""
        return EtoroConfig(
            api_key=self.api_key,
            user_key=user_key,
            base_url=self.base_url,
            target_portfolio_name=self.target_portfolio_name,
        )


@dataclass(frozen=True)
class LiveEtoroClients:
    """Per-book eToro clients for allowlisted live order execution."""

    trend: EtoroClient | None = None
    spike_explore: EtoroClient | None = None

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        http_client: httpx.Client | None = None,
    ) -> LiveEtoroClients:
        """Build live clients with book-specific user keys from the environment."""
        source = _load_environ(environ)
        api_key = source.get(API_KEY_ENV, "").strip()
        if not api_key:
            raise MissingCredentialsError(
                f"Missing required environment: {API_KEY_ENV}"
            )
        target_portfolio_name = (
            source.get(TARGET_PORTFOLIO_NAME_ENV, "").strip() or TARGET_PORTFOLIO_NAME
        )
        return cls(
            trend=_optional_client_for_live_book(
                "trend",
                api_key=api_key,
                target_portfolio_name=target_portfolio_name,
                environ=source,
                http_client=http_client,
            ),
            spike_explore=_optional_client_for_live_book(
                "spike_explore",
                api_key=api_key,
                target_portfolio_name=target_portfolio_name,
                environ=source,
                http_client=http_client,
            ),
        )

    @classmethod
    def uniform(cls, client: EtoroClient) -> LiveEtoroClients:
        """Use one client for every allowlisted live book (tests)."""
        return cls(trend=client, spike_explore=client)

    def client_for_book(self, book: str) -> EtoroClient | None:
        """Return the live client for one allowlisted book, if configured."""
        if book == "trend":
            return self.trend
        if book == "spike_explore":
            return self.spike_explore
        return None


def resolve_user_key_for_book(book: str, environ: Mapping[str, str]) -> str:
    """Resolve the user key for one allowlisted live book."""
    book_env = LIVE_BOOK_USER_KEY_ENVS.get(book)
    if book_env is None:
        raise ValueError(f"no live user key mapping for book {book!r}")
    user_key = environ.get(book_env, "").strip()
    if not user_key:
        raise MissingCredentialsError(missing_user_key_message_for_book(book))
    return user_key


def missing_user_key_message_for_book(book: str) -> str:
    """Return a fail-closed message naming env vars for one live book."""
    book_env = LIVE_BOOK_USER_KEY_ENVS.get(book)
    if book_env is None:
        raise ValueError(f"no live user key mapping for book {book!r}")
    return f"Missing required environment for book {book}: {book_env}"


ACCOUNT_BOOK_CHOICES = frozenset({"trend", "spike_explore", "ladder", "buy_the_dip"})


def etoro_config_for_account_book(
    book: str,
    environ: Mapping[str, str] | None = None,
) -> EtoroConfig:
    """Build eToro config for portfolio/account CLI (per-book user key)."""
    if book not in ACCOUNT_BOOK_CHOICES:
        raise ValueError(
            f"unsupported account book {book!r}; "
            f"choose one of: {', '.join(sorted(ACCOUNT_BOOK_CHOICES))}"
        )
    if book == "ladder":
        return ladder_etoro_config_from_env(environ)
    if book == "buy_the_dip":
        return buy_the_dip_etoro_config_from_env(environ)
    source = _load_environ(environ)
    api_key = source.get(API_KEY_ENV, "").strip()
    if not api_key:
        raise MissingCredentialsError(f"Missing required environment: {API_KEY_ENV}")
    user_key = resolve_user_key_for_book(book, source)
    target_portfolio_name = (
        source.get(TARGET_PORTFOLIO_NAME_ENV, "").strip() or TARGET_PORTFOLIO_NAME
    )
    return EtoroConfig(
        api_key=api_key,
        user_key=user_key,
        target_portfolio_name=target_portfolio_name,
    )


def missing_ladder_user_key_message() -> str:
    """Fail-closed message for the dedicated ladder sub-portfolio key."""
    return f"Missing required environment: {LADDER_USER_KEY_ENV}"


def resolve_ladder_user_key(environ: Mapping[str, str]) -> str:
    """Return the ladder book user key (no fallback to ETORO_USER_KEY)."""
    user_key = environ.get(LADDER_USER_KEY_ENV, "").strip()
    if not user_key:
        raise MissingCredentialsError(missing_ladder_user_key_message())
    return user_key


def ladder_etoro_config_from_env(
    environ: Mapping[str, str] | None = None,
) -> EtoroConfig:
    """Build eToro config for the ladder live book (dedicated user key only)."""
    source = _load_environ(environ)
    api_key = source.get(API_KEY_ENV, "").strip()
    if not api_key:
        raise MissingCredentialsError(f"Missing required environment: {API_KEY_ENV}")
    user_key = resolve_ladder_user_key(source)
    portfolio_name = (
        source.get(LADDER_PORTFOLIO_NAME_ENV, "").strip()
        or DEFAULT_LADDER_PORTFOLIO_NAME
    )
    return EtoroConfig(
        api_key=api_key,
        user_key=user_key,
        target_portfolio_name=portfolio_name,
    )


def ladder_client_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    http_client: httpx.Client | None = None,
    request_id_factory: Any = uuid.uuid4,
) -> EtoroClient:
    """eToro client scoped to the ladder sub-portfolio user key."""
    config = ladder_etoro_config_from_env(environ)
    return EtoroClient(
        config,
        http_client=http_client,
        request_id_factory=request_id_factory,
    )


def missing_port1_user_key_message() -> str:
    """Fail-closed message for the spike_explore / port1 book user key."""
    return f"Missing required environment: {SPIKE_USER_KEY_ENV}"


def resolve_port1_user_key(environ: Mapping[str, str]) -> str:
    """Return the spike_explore user key (port1 book); no fallback to ETORO_USER_KEY."""
    user_key = environ.get(SPIKE_USER_KEY_ENV, "").strip()
    if not user_key:
        raise MissingCredentialsError(missing_port1_user_key_message())
    return user_key


def port1_ladder_etoro_config_from_env(
    environ: Mapping[str, str] | None = None,
) -> EtoroConfig:
    """Build eToro config for ladder campaigns on the port1 (spike_explore) book."""
    source = _load_environ(environ)
    api_key = source.get(API_KEY_ENV, "").strip()
    if not api_key:
        raise MissingCredentialsError(f"Missing required environment: {API_KEY_ENV}")
    user_key = resolve_port1_user_key(source)
    portfolio_name = (
        source.get(TARGET_PORTFOLIO_NAME_ENV, "").strip() or TARGET_PORTFOLIO_NAME
    )
    return EtoroConfig(
        api_key=api_key,
        user_key=user_key,
        target_portfolio_name=portfolio_name,
    )


def port1_ladder_client_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    http_client: httpx.Client | None = None,
    request_id_factory: Any = uuid.uuid4,
) -> EtoroClient:
    """eToro client for ladder-shorting campaigns routed to the port1 book."""
    config = port1_ladder_etoro_config_from_env(environ)
    return EtoroClient(
        config,
        http_client=http_client,
        request_id_factory=request_id_factory,
    )


def missing_buy_the_dip_user_key_message() -> str:
    return f"Missing required environment: {BUY_THE_DIP_USER_KEY_ENV}"


def resolve_buy_the_dip_user_key(environ: Mapping[str, str]) -> str:
    """Return the Buy-the-Dip book user key (no fallback to other book keys)."""
    user_key = environ.get(BUY_THE_DIP_USER_KEY_ENV, "").strip()
    if not user_key:
        raise MissingCredentialsError(missing_buy_the_dip_user_key_message())
    return user_key


def buy_the_dip_etoro_config_from_env(
    environ: Mapping[str, str] | None = None,
) -> EtoroConfig:
    source = _load_environ(environ)
    api_key = source.get(API_KEY_ENV, "").strip()
    if not api_key:
        raise MissingCredentialsError(f"Missing required environment: {API_KEY_ENV}")
    user_key = resolve_buy_the_dip_user_key(source)
    portfolio_name = (
        source.get(BUY_THE_DIP_PORTFOLIO_NAME_ENV, "").strip()
        or DEFAULT_BUY_THE_DIP_PORTFOLIO_NAME
    )
    return EtoroConfig(
        api_key=api_key,
        user_key=user_key,
        target_portfolio_name=portfolio_name,
    )


def buy_the_dip_client_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    http_client: httpx.Client | None = None,
    request_id_factory: Any = uuid.uuid4,
) -> EtoroClient:
    config = buy_the_dip_etoro_config_from_env(environ)
    return EtoroClient(
        config,
        http_client=http_client,
        request_id_factory=request_id_factory,
    )


def redact_sensitive_values(text: str, *secrets: str) -> str:
    """Replace credential substrings for safe operator-facing errors."""
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "<redacted>")
    return redacted


def ladder_error_message(exc: BaseException, environ: Mapping[str, str]) -> str:
    """Format an exception without leaking the ladder user key."""
    try:
        user_key = resolve_ladder_user_key(environ)
    except MissingCredentialsError:
        user_key = ""
    return redact_sensitive_values(str(exc), user_key)


def buy_the_dip_error_message(exc: BaseException, environ: Mapping[str, str]) -> str:
    try:
        user_key = resolve_buy_the_dip_user_key(environ)
    except MissingCredentialsError:
        user_key = ""
    return redact_sensitive_values(str(exc), user_key)


def _load_environ(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    if environ is None:
        load_dotenv(dotenv_path=Path.cwd() / ".env")
        return os.environ
    return environ


def _optional_client_for_live_book(
    book: str,
    *,
    api_key: str,
    target_portfolio_name: str,
    environ: Mapping[str, str],
    http_client: httpx.Client | None,
) -> EtoroClient | None:
    try:
        user_key = resolve_user_key_for_book(book, environ)
    except MissingCredentialsError:
        return None
    config = EtoroConfig(
        api_key=api_key,
        user_key=user_key,
        target_portfolio_name=target_portfolio_name,
    )
    return EtoroClient(config, http_client=http_client)


class EtoroClient:
    """eToro client for read-only data and gated agent-portfolio order POSTs."""

    def __init__(
        self,
        config: EtoroConfig,
        *,
        http_client: httpx.Client | None = None,
        request_id_factory: Any = uuid.uuid4,
    ) -> None:
        self._config = config
        self._http_client = http_client
        self._request_id_factory = request_id_factory

    def list_agent_portfolios(self) -> list[dict[str, Any]]:
        """Return all agent portfolios for the configured user key."""
        data = self._get_json(AGENT_PORTFOLIOS_PATH)
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            portfolios = (
                data.get("agentPortfolios")
                or data.get("subPortfolios")
                or data.get("items")
                or data.get("data")
            )
            if isinstance(portfolios, list):
                return [item for item in portfolios if isinstance(item, dict)]
        raise EtoroApiError("eToro API returned an unexpected portfolio response.")

    def get_account_portfolio(self) -> dict[str, Any]:
        """Return account PnL and portfolio details for the real account."""
        data = self._get_json(ACCOUNT_PNL_PATH)
        if not isinstance(data, dict):
            raise EtoroApiError("eToro API returned an unexpected account response.")

        client_portfolio = data.get("clientPortfolio")
        if isinstance(client_portfolio, dict):
            return client_portfolio
        raise EtoroApiError("eToro API returned an unexpected account response.")

    def find_agent_portfolio(self, name: str = TARGET_PORTFOLIO_NAME) -> dict[str, Any]:
        """Find one agent portfolio by display name."""
        for portfolio in self.list_agent_portfolios():
            portfolio_name = _first_present(
                portfolio,
                "name",
                "agentPortfolioName",
                "subPortfolioName",
                "displayName",
            )
            if portfolio_name == name or (
                isinstance(portfolio_name, str)
                and portfolio_name.startswith(f"{name}-")
            ):
                return portfolio
        raise PortfolioNotFoundError(f"Agent portfolio named {name!r} was not found.")

    def search_instruments(
        self,
        *,
        fields: str,
        page_size: int = 20,
        page_number: int = 1,
        filters: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Search eToro instruments and return response items."""
        params: dict[str, Any] = {
            "fields": fields,
            "pageSize": page_size,
            "pageNumber": page_number,
        }
        if filters:
            params.update(filters)
        data = self._get_json(MARKET_DATA_SEARCH_PATH, params=params)
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return [item for item in data["items"] if isinstance(item, dict)]
        raise EtoroApiError("eToro API returned an unexpected instrument response.")

    def resolve_instrument(self, symbol: str) -> dict[str, Any]:
        """Resolve one instrument by local symbol or display name."""
        fields = ",".join(
            [
                "instrumentId",
                "displayname",
                "instrumentType",
                "internalSymbolFull",
                "isCurrentlyTradable",
                "isExchangeOpen",
                "isBuyEnabled",
                "currentRate",
                "cvtBid",
                "cvtAsk",
            ]
        )
        items = self.search_instruments(
            fields=fields,
            page_size=20,
            filters={"displayname": symbol},
        )
        normalized_symbol = symbol.casefold()
        for item in items:
            candidates = [
                item.get("displayname"),
                item.get("internalSymbolFull"),
                item.get("symbol"),
            ]
            if any(
                isinstance(candidate, str) and normalized_symbol in candidate.casefold()
                for candidate in candidates
            ):
                return item
        if items:
            return items[0]
        raise EtoroApiError(f"eToro API did not return an instrument for {symbol!r}.")

    def get_candles(
        self,
        *,
        instrument_id: int,
        interval: str,
        candles_count: int,
        direction: str = "desc",
    ) -> list[dict[str, Any]]:
        """Return flattened candle history for one instrument."""
        if candles_count < 1:
            raise ValueError("candles_count must be at least 1")
        request_count = min(candles_count, ETORO_MAX_CANDLES_PER_REQUEST)
        path = (
            f"/market-data/instruments/{instrument_id}/history/candles/"
            f"{direction}/{interval}/{request_count}"
        )
        data = self._get_json(path)
        if not isinstance(data, dict) or not isinstance(data.get("candles"), list):
            raise EtoroApiError("eToro API returned an unexpected candle response.")

        candles: list[dict[str, Any]] = []
        for group in data["candles"]:
            if isinstance(group, dict) and isinstance(group.get("candles"), list):
                candles.extend(
                    item for item in group["candles"] if isinstance(item, dict)
                )
        return candles

    def list_trade_history(
        self,
        *,
        min_date: str,
        page: int | None = None,
        page_size: int | None = None,
    ) -> tuple[BrokerClosedTrade, ...]:
        """Return closed trades since ``min_date`` (YYYY-MM-DD)."""
        params: dict[str, Any] = {"minDate": min_date}
        if page is not None:
            params["page"] = page
        if page_size is not None:
            params["pageSize"] = page_size
        data = self._get_json(TRADE_HISTORY_PATH, params=params)
        if not isinstance(data, list):
            raise EtoroApiError(
                "eToro API returned an unexpected trade history response."
            )
        parsed: list[BrokerClosedTrade] = []
        for item in data:
            if not isinstance(item, Mapping):
                continue
            trade = broker_closed_trade_from_mapping(item)
            if trade is not None:
                parsed.append(trade)
        return tuple(parsed)

    def get_rates(self, instrument_ids: list[int]) -> list[dict[str, Any]]:
        """Return current market rates for the requested instruments."""
        data = self._get_json(
            MARKET_DATA_RATES_PATH,
            params={"instrumentIds": ",".join(str(item) for item in instrument_ids)},
        )
        if isinstance(data, dict) and isinstance(data.get("rates"), list):
            return [item for item in data["rates"] if isinstance(item, dict)]
        raise EtoroApiError("eToro API returned an unexpected rates response.")

    def place_market_order_by_amount(
        self,
        *,
        instrument_id: int,
        is_buy: bool,
        amount: float,
        leverage: int = 1,
        stop_loss_rate: float | None = None,
        take_profit_rate: float | None = None,
        idempotency_request_id: str | None = None,
    ) -> dict[str, Any]:
        """Open an agent-portfolio market order sized by USD amount."""
        payload: dict[str, Any] = {
            "InstrumentID": instrument_id,
            "IsBuy": is_buy,
            "Leverage": leverage,
            "Amount": amount,
        }
        if stop_loss_rate is not None:
            payload["StopLossRate"] = stop_loss_rate
        if take_profit_rate is not None:
            payload["TakeProfitRate"] = take_profit_rate
        data = self._post_json(
            MARKET_OPEN_BY_AMOUNT_PATH,
            json=payload,
            request_id=idempotency_request_id,
        )
        if not isinstance(data, dict):
            raise EtoroApiError("eToro API returned an unexpected open-order response.")
        return data

    def close_market_position(
        self,
        *,
        position_id: int,
        instrument_id: int,
        units_to_deduct: float | None = None,
    ) -> dict[str, Any]:
        """Close an agent-portfolio position by ``positionID``."""
        path = MARKET_CLOSE_POSITION_PATH.format(position_id=position_id)
        payload: dict[str, Any] = {"InstrumentId": instrument_id}
        if units_to_deduct is not None:
            payload["UnitsToDeduct"] = units_to_deduct
        else:
            payload["UnitsToDeduct"] = None
        data = self._post_json(path, json=payload)
        if not isinstance(data, dict):
            raise EtoroApiError(
                "eToro API returned an unexpected close-order response."
            )
        return data

    def find_open_position_id(
        self,
        *,
        instrument_id: int | None = None,
        is_buy: bool | None = None,
        order_id: int | None = None,
        exclude_position_ids: frozenset[int] | None = None,
    ) -> int | None:
        """Return one open broker ``positionID`` when the match is unambiguous.

        With ``order_id``, matches the position's ``orderID`` field (live evidence:
        filled positions carry the opening order id). With ``instrument_id`` and
        ``is_buy``, matches instrument and side. ``exclude_position_ids`` limits
        candidates to positions absent from a pre-place snapshot (positions diff).
        """
        if order_id is None and instrument_id is None:
            raise ValueError("order_id or instrument_id is required")
        candidates: list[int] = []
        for position in self.list_open_broker_positions():
            if exclude_position_ids and position.position_id in exclude_position_ids:
                continue
            if order_id is not None:
                if position.order_id != order_id:
                    continue
            else:
                if (
                    instrument_id is not None
                    and position.instrument_id != instrument_id
                ):
                    continue
                if is_buy is not None and position.is_buy is not is_buy:
                    continue
            candidates.append(position.position_id)
        if len(candidates) == 1:
            return candidates[0]
        if order_id is None and exclude_position_ids is None and candidates:
            return candidates[0]
        return None

    def list_open_broker_positions(self) -> tuple[BrokerOpenPosition, ...]:
        """Return open broker positions from the real account portfolio."""
        portfolio = self.get_account_portfolio()
        positions = portfolio.get("positions")
        if not isinstance(positions, list):
            return ()
        parsed: list[BrokerOpenPosition] = []
        for position in positions:
            if not isinstance(position, Mapping):
                continue
            position_id = _position_id(position)
            instrument_id = _position_instrument_id(position)
            is_buy = position.get("isBuy")
            if (
                position_id is None
                or instrument_id is None
                or not isinstance(is_buy, bool)
            ):
                continue
            amount = _optional_positive_float(
                _first_present(position, "amount", "openRateAmount", "invested")
            )
            open_rate = _optional_positive_float(
                _first_present(position, "openRate", "open_rate", "rate")
            )
            stop_loss_rate = _optional_positive_float(
                _first_present(position, "stopLossRate", "stop_loss_rate")
            )
            take_profit_rate = _optional_positive_float(
                _first_present(position, "takeProfitRate", "take_profit_rate")
            )
            parsed.append(
                BrokerOpenPosition(
                    position_id=position_id,
                    instrument_id=instrument_id,
                    is_buy=is_buy,
                    order_id=_order_id(position),
                    amount=amount,
                    open_rate=open_rate,
                    stop_loss_rate=stop_loss_rate,
                    take_profit_rate=take_profit_rate,
                )
            )
        return tuple(parsed)

    def list_open_position_ids(self) -> frozenset[int]:
        """Return the set of open broker ``positionID`` values."""
        return frozenset(
            position.position_id for position in self.list_open_broker_positions()
        )

    def lookup_order(
        self,
        order_id: int,
        *,
        timeout: float = DEFAULT_ORDER_LOOKUP_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        """Return order status and position executions for one order id.

        Uses the documented v2 lookup endpoint:
        ``GET /api/v2/trading/info/orders:lookup?orderId=...``
        """
        data = self._get_json(
            ORDER_LOOKUP_PATH,
            params={"orderId": order_id},
            base_url=V2_BASE_URL,
            timeout=timeout,
        )
        if not isinstance(data, dict):
            raise EtoroApiError(
                "eToro API returned an unexpected order lookup response."
            )
        return data

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._config.api_key,
            "x-user-key": self._config.user_key,
            "x-request-id": str(self._request_id_factory()),
        }

    def _get_json(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        max_attempts: int = DEFAULT_READ_MAX_ATTEMPTS,
        sleep: Callable[[float], None] | None = None,
        random_uniform: Callable[[float, float], float] | None = None,
    ) -> Any:
        sleep_fn = sleep if sleep is not None else time.sleep
        jitter_fn = random_uniform if random_uniform is not None else random.uniform
        resolved_base_url = base_url or self._config.base_url
        request_target = path
        if resolved_base_url != self._config.base_url:
            request_target = f"{resolved_base_url.rstrip('/')}{path}"
        request_timeout = (
            timeout if timeout is not None else DEFAULT_READ_TIMEOUT_SECONDS
        )
        last_error: EtoroApiError | None = None
        for attempt in range(max_attempts):
            if attempt > 0:
                sleep_fn(_read_retry_delay_seconds(attempt - 1, jitter_fn))
            try:
                if self._http_client is None:
                    with httpx.Client(
                        base_url=resolved_base_url, timeout=request_timeout
                    ) as client:
                        response = client.get(
                            request_target,
                            headers=self._headers(),
                            params=params,
                        )
                else:
                    response = self._http_client.get(
                        request_target,
                        headers=self._headers(),
                        params=params,
                        timeout=request_timeout,
                    )
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                last_error = EtoroApiError(_response_error_message(exc.response))
                if not _is_retryable_http_status(exc.response.status_code):
                    raise last_error from exc
            except httpx.RequestError as exc:
                last_error = EtoroApiError(f"eToro API request failed: {exc}")
            else:
                try:
                    return response.json()
                except ValueError as exc:
                    raise EtoroApiError(
                        "eToro API returned an invalid JSON response."
                    ) from exc
            if attempt + 1 >= max_attempts:
                assert last_error is not None
                raise last_error
        raise EtoroApiError("eToro API request failed after retries.")

    def _post_json(
        self,
        path: str,
        *,
        json: Mapping[str, Any],
        request_id: str | None = None,
    ) -> Any:
        headers = {**self._headers(), "Content-Type": "application/json"}
        if request_id is not None:
            headers["x-request-id"] = request_id
        try:
            if self._http_client is None:
                with httpx.Client(
                    base_url=self._config.base_url, timeout=10.0
                ) as client:
                    response = client.post(
                        path,
                        headers=headers,
                        json=dict(json),
                    )
            else:
                response = self._http_client.post(
                    path,
                    headers=headers,
                    json=dict(json),
                )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise EtoroApiError(_response_error_message(exc.response)) from exc
        except httpx.RequestError as exc:
            raise EtoroApiError(f"eToro API request failed: {exc}") from exc

        try:
            return response.json()
        except ValueError as exc:
            raise EtoroApiError("eToro API returned an invalid JSON response.") from exc


def format_portfolio_details(portfolio: Mapping[str, Any]) -> str:
    """Format selected portfolio fields for human-readable CLI output."""
    token = _first_present(portfolio, "userToken", "token", "tokenMetadata")
    if isinstance(token, Mapping):
        token_details = _format_mapping(token)
    elif token is None:
        token_details = "not returned"
    else:
        token_details = str(token)

    lines = [
        "eToro agent portfolio found:",
        f"ID: {_display(portfolio, 'id', 'agentPortfolioId', 'subPortfolioId')}",
        f"Name: {_display(portfolio, 'name', 'agentPortfolioName', 'subPortfolioName', 'displayName')}",
        f"GCID: {_display(portfolio, 'gcid', 'GCID', 'cid', 'CID', 'agentPortfolioGcid')}",
        f"Virtual balance: {_display(portfolio, 'virtualBalance', 'virtualBalanceInUsd', 'agentPortfolioVirtualBalance')}",
        f"Mirror ID: {_display(portfolio, 'mirrorId', 'copyId')}",
        f"Created date: {_display(portfolio, 'createdAt', 'createdDate')}",
        f"Token metadata: {token_details}",
    ]
    return "\n".join(lines)


def format_account_portfolio(account_portfolio: Mapping[str, Any]) -> str:
    """Format approved account PnL fields for human-readable CLI output."""
    lines = [
        "eToro account portfolio:",
        f"Credit: {_display(account_portfolio, 'credit')}",
        f"Unrealized PnL: {_display(account_portfolio, 'unrealizedPnL')}",
        f"Bonus credit: {_display(account_portfolio, 'bonusCredit')}",
        f"Open positions count: {_positions_count(account_portfolio)}",
        f"Total open position PnL: {_total_position_pnl(account_portfolio)}",
    ]
    return "\n".join(lines)


def _display(portfolio: Mapping[str, Any], *keys: str) -> str:
    value = _first_present(portfolio, *keys)
    if value is None:
        return "not returned"
    return str(value)


def _first_present(portfolio: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in portfolio and portfolio[key] is not None:
            return portfolio[key]
    return None


def _positions_count(account_portfolio: Mapping[str, Any]) -> str:
    positions = account_portfolio.get("positions")
    if not isinstance(positions, list):
        return "not returned"
    return str(len(positions))


def _total_position_pnl(account_portfolio: Mapping[str, Any]) -> str:
    positions = account_portfolio.get("positions")
    if not isinstance(positions, list):
        return "not returned"

    total = 0
    found_pnl = False
    for position in positions:
        if not isinstance(position, Mapping):
            continue
        pnl = position.get("pnL")
        if isinstance(pnl, bool) or not isinstance(pnl, int | float):
            continue
        total += pnl
        found_pnl = True
    return str(total) if found_pnl else "not returned"


def _format_mapping(value: Mapping[str, Any]) -> str:
    visible_parts = [
        f"{key}={item}"
        for key, item in value.items()
        if item is not None and "secret" not in key.lower() and "key" not in key.lower()
    ]
    return ", ".join(visible_parts) if visible_parts else "not returned"


@dataclass(frozen=True)
class BrokerOpenPosition:
    """One open position returned from the broker portfolio."""

    position_id: int
    instrument_id: int
    is_buy: bool
    order_id: int | None = None
    amount: float | None = None
    open_rate: float | None = None
    stop_loss_rate: float | None = None
    take_profit_rate: float | None = None


@dataclass(frozen=True)
class BrokerClosedTrade:
    """One closed trade row from broker trade history."""

    position_id: int
    instrument_id: int
    is_buy: bool
    close_rate: float
    close_timestamp: str


def broker_open_position_by_id(
    broker_positions: tuple[BrokerOpenPosition, ...],
    position_id: int,
) -> BrokerOpenPosition | None:
    """Return one open broker position when ``position_id`` matches."""
    for position in broker_positions:
        if position.position_id == position_id:
            return position
    return None


def ledger_entry_price_from_sources(
    *,
    signal_price: float | None,
    broker_position: BrokerOpenPosition | None,
) -> float | None:
    """Pick a ledger entry price; broker ``openRate`` wins over signal price."""
    if broker_position is not None and broker_position.open_rate is not None:
        return broker_position.open_rate
    if signal_price is not None and signal_price > 0:
        return signal_price
    return None


@dataclass(frozen=True)
class OrderLookupFill:
    """Parsed fields from ``GET /trading/info/orders:lookup``."""

    position_id: int | None
    avg_price: float | None
    state: str | None
    stop_loss_rate: float | None
    instrument_id: int | None
    is_buy: bool | None
    execution_count: int


@dataclass(frozen=True)
class PositionResolutionResult:
    """Outcome of resolving a broker position id after a live place."""

    position_id: int | None
    method: str | None
    ambiguous: bool = False
    unresolved_reason: str | None = None
    open_rate: float | None = None
    lookup_status: str | None = None
    lookup_error: str | None = None


def _normalize_lookup_state_value(raw: Any) -> str | None:
    """Map broker order lookup state/status (string or nested object) to one label."""
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    if isinstance(raw, Mapping):
        name = raw.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
        code = raw.get("errorCode")
        if code is not None:
            return str(code)
        state_id = raw.get("id")
        if state_id is not None:
            return str(state_id)
        return None
    return str(raw)


def _order_lookup_state(response: Mapping[str, Any]) -> str | None:
    raw = _first_present(response, "state", "status", "statusID", "orderState")
    return _normalize_lookup_state_value(raw)


def lookup_status_rejected_with_no_executions(response: Mapping[str, Any]) -> bool:
    """True when order lookup shows a terminal reject/cancel and no fills."""
    state = _order_lookup_state(response)
    if not order_lookup_state_rejected(state):
        return False
    executions_raw = response.get("positionExecutions")
    if not isinstance(executions_raw, list):
        return True
    return len(executions_raw) == 0


def broker_error_from_lookup(response: Mapping[str, Any]) -> str | None:
    parts: list[str] = []
    status = _order_lookup_state(response)
    if status is not None:
        parts.append(status)
    status_obj = response.get("status")
    if isinstance(status_obj, Mapping):
        code = status_obj.get("errorCode")
        message = status_obj.get("errorMessage")
    else:
        code = response.get("errorCode")
        message = response.get("errorMessage") or response.get("message")
    if code is not None:
        parts.append(f"errorCode={code}")
    if message is not None:
        parts.append(str(message))
    if not parts:
        return None
    return " ".join(parts)


def _execution_opening_avg_price(execution: Mapping[str, Any]) -> float | None:
    opening = execution.get("openingData")
    if isinstance(opening, Mapping):
        return _optional_positive_float(
            _first_present(opening, "avgPrice", "averagePrice", "openRate")
        )
    return _optional_positive_float(
        _first_present(execution, "avgPrice", "averagePrice", "openRate")
    )


_ORDER_LOOKUP_REJECTED_STATES = frozenset(
    {
        "cancelled",
        "canceled",
        "rejected",
        "failed",
        "expired",
    }
)


def order_lookup_state_rejected(state: str | None) -> bool:
    if state is None:
        return False
    return state.strip().lower() in _ORDER_LOOKUP_REJECTED_STATES


def fill_from_order_lookup(response: Mapping[str, Any]) -> OrderLookupFill:
    """Parse position id, fill price, and metadata from an order lookup response."""
    state = _order_lookup_state(response)
    stop_loss_rate = _optional_positive_float(
        _first_present(response, "stopLossRate", "StopLossRate")
    )
    instrument_id = _position_instrument_id(response)
    is_buy_raw = response.get("isBuy")
    is_buy = is_buy_raw if isinstance(is_buy_raw, bool) else None

    executions_raw = response.get("positionExecutions")
    executions: list[Mapping[str, Any]] = []
    if isinstance(executions_raw, list):
        executions = [item for item in executions_raw if isinstance(item, Mapping)]

    position_id: int | None = None
    avg_price: float | None = None
    if len(executions) == 1:
        execution = executions[0]
        position_id = _position_id(execution)
        avg_price = _execution_opening_avg_price(execution)
        if instrument_id is None:
            instrument_id = _position_instrument_id(execution)
        if is_buy is None:
            buy_flag = execution.get("isBuy")
            if isinstance(buy_flag, bool):
                is_buy = buy_flag
    elif len(executions) > 1:
        position_ids = position_ids_from_order_lookup(response)
        if len(position_ids) == 1:
            position_id = next(iter(position_ids))

    return OrderLookupFill(
        position_id=position_id,
        avg_price=avg_price,
        state=state,
        stop_loss_rate=stop_loss_rate,
        instrument_id=instrument_id,
        is_buy=is_buy,
        execution_count=len(executions),
    )


def open_rate_for_broker_position_id(
    client: EtoroClient,
    position_id: int,
) -> float | None:
    """Return ``openRate`` for one open broker position when present."""
    for position in client.list_open_broker_positions():
        if position.position_id == position_id:
            return position.open_rate
    return None


def _safe_open_rate_for_broker_position_id(
    client: EtoroClient,
    position_id: int,
) -> float | None:
    try:
        return open_rate_for_broker_position_id(client, position_id)
    except EtoroApiError:
        return None


def sl_tp_rates_from_open_response(
    response: Mapping[str, Any],
) -> tuple[float | None, float | None]:
    """Return stop/take-profit rates echoed in a market-open POST response."""
    order_for_open = response.get("orderForOpen")
    if not isinstance(order_for_open, Mapping):
        return None, None
    stop_loss = _optional_positive_float(
        _first_present(order_for_open, "stopLossRate", "StopLossRate")
    )
    take_profit = _optional_positive_float(
        _first_present(order_for_open, "takeProfitRate", "TakeProfitRate")
    )
    return stop_loss, take_profit


def broker_closed_trade_from_mapping(
    item: Mapping[str, Any],
) -> BrokerClosedTrade | None:
    """Parse one trade-history row when required fields are present."""
    position_id = _position_id(item)
    instrument_id = _position_instrument_id(item)
    is_buy = item.get("isBuy")
    close_rate = _optional_positive_float(
        _first_present(item, "closeRate", "close_rate")
    )
    close_timestamp = item.get("closeTimestamp") or item.get("close_timestamp")
    if (
        position_id is None
        or instrument_id is None
        or not isinstance(is_buy, bool)
        or close_rate is None
        or not isinstance(close_timestamp, str)
        or not close_timestamp.strip()
    ):
        return None
    return BrokerClosedTrade(
        position_id=position_id,
        instrument_id=instrument_id,
        is_buy=is_buy,
        close_rate=close_rate,
        close_timestamp=close_timestamp.strip(),
    )


def closed_trade_for_position(
    trades: tuple[BrokerClosedTrade, ...],
    position_id: int,
) -> BrokerClosedTrade | None:
    """Return the trade-history row for one broker position id when unique."""
    matches = [trade for trade in trades if trade.position_id == position_id]
    if len(matches) == 1:
        return matches[0]
    return None


def trade_history_index_for_min_date(
    client: EtoroClient,
    *,
    min_date: str,
    cache: dict[str, dict[int, BrokerClosedTrade]],
    page_size: int = DEFAULT_TRADE_HISTORY_PAGE_SIZE,
    max_pages: int = MAX_TRADE_HISTORY_PAGES,
) -> dict[int, BrokerClosedTrade]:
    """Paginate trade history for one ``min_date`` and index rows by position id."""
    if min_date in cache:
        return cache[min_date]
    indexed: dict[int, BrokerClosedTrade] = {}
    for page in range(1, max_pages + 1):
        batch = client.list_trade_history(
            min_date=min_date,
            page=page,
            page_size=page_size,
        )
        if not batch:
            break
        for trade in batch:
            indexed[trade.position_id] = trade
        if len(batch) < page_size:
            break
    cache[min_date] = indexed
    return indexed


def order_id_from_open_response(response: Mapping[str, Any]) -> int | None:
    """Return the broker order id from a market-open POST response, if present."""
    order_for_open = response.get("orderForOpen")
    if isinstance(order_for_open, Mapping):
        order_id = _order_id(order_for_open)
        if order_id is not None:
            return order_id
    return _order_id(response)


def position_ids_from_order_lookup(response: Mapping[str, Any]) -> frozenset[int]:
    """Return distinct broker position ids from an order lookup response."""
    found: set[int] = set()
    for key in ("positionExecutions", "positions", "positionExecution"):
        items = response.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            position_id = _position_id(item)
            if position_id is not None:
                found.add(position_id)
    if found:
        return frozenset(found)
    order_for_open = response.get("orderForOpen")
    if isinstance(order_for_open, Mapping):
        position_id = position_id_from_open_response(order_for_open)
        if position_id is not None:
            return frozenset({position_id})
    position_id = _position_id_from_open_container(response)
    if position_id is not None:
        return frozenset({position_id})
    return frozenset()


def position_id_from_order_lookup(response: Mapping[str, Any]) -> int | None:
    """Return one broker position id from order lookup when unambiguous."""
    position_ids = position_ids_from_order_lookup(response)
    if len(position_ids) == 1:
        return next(iter(position_ids))
    return None


def resolve_position_id_after_place(
    client: EtoroClient,
    *,
    place_response: Mapping[str, Any],
    instrument_id: int,
    is_buy: bool,
    positions_before: frozenset[int],
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    max_order_lookup_attempts: int = DEFAULT_ORDER_LOOKUP_ATTEMPTS,
    order_lookup_delay_seconds: float = DEFAULT_ORDER_LOOKUP_DELAY_SECONDS,
    resolution_deadline_seconds: float = DEFAULT_RESOLUTION_DEADLINE_SECONDS,
    order_lookup_timeout_seconds: float = DEFAULT_ORDER_LOOKUP_TIMEOUT_SECONDS,
) -> PositionResolutionResult:
    """Resolve broker position id after a successful market-open POST.

    Resolution order:
    1. Parse the place response directly.
    2. Until the deadline: poll order lookup, then portfolio ``orderID`` match
       (at most one portfolio read per round).
    Unresolved rows rely on per-tick order-id resolution; no positions-diff link.
    """
    del max_order_lookup_attempts  # deadline-driven polling; kept for call-site compat
    del instrument_id, is_buy, positions_before  # no positions-diff link at place time
    deadline_at = monotonic() + resolution_deadline_seconds
    round_delay = order_lookup_delay_seconds

    def deadline_exceeded() -> bool:
        return monotonic() >= deadline_at

    def wait_between_rounds() -> None:
        if deadline_exceeded():
            return
        sleep(round_delay)

    position_id = position_id_from_open_response(place_response)
    if position_id is not None:
        open_rate = _safe_open_rate_for_broker_position_id(client, position_id)
        return PositionResolutionResult(
            position_id=position_id,
            method="response",
            open_rate=open_rate,
        )

    order_id = order_id_from_open_response(place_response)
    lookup_status: str | None = None
    lookup_error: str | None = None
    skip_order_lookup = False

    if order_id is not None:
        while not deadline_exceeded():
            if not skip_order_lookup and not deadline_exceeded():
                try:
                    lookup_response = client.lookup_order(
                        order_id,
                        timeout=order_lookup_timeout_seconds,
                    )
                except EtoroApiError as exc:
                    lookup_error = f"{type(exc).__name__}: {exc}"
                    if _is_order_lookup_not_found_error(exc):
                        skip_order_lookup = True
                else:
                    lookup_error = None
                    fill = fill_from_order_lookup(lookup_response)
                    lookup_status = fill.state
                    if order_lookup_state_rejected(fill.state):
                        lookup_error = broker_error_from_lookup(lookup_response)
                        return PositionResolutionResult(
                            position_id=None,
                            method=None,
                            ambiguous=False,
                            unresolved_reason="rejected",
                            lookup_status=lookup_status,
                            lookup_error=lookup_error,
                        )
                    lookup_position_ids = position_ids_from_order_lookup(
                        lookup_response
                    )
                    if len(lookup_position_ids) > 1:
                        return PositionResolutionResult(
                            position_id=None,
                            method=None,
                            ambiguous=True,
                            lookup_status=lookup_status,
                            lookup_error=lookup_error,
                        )
                    if fill.position_id is not None and len(lookup_position_ids) == 1:
                        open_rate = fill.avg_price
                        if open_rate is None and not deadline_exceeded():
                            open_rate = _safe_open_rate_for_broker_position_id(
                                client, fill.position_id
                            )
                        return PositionResolutionResult(
                            position_id=fill.position_id,
                            method="order_lookup",
                            open_rate=open_rate,
                            lookup_status=lookup_status,
                        )

            if deadline_exceeded():
                break
            try:
                round_positions = client.list_open_broker_positions()
            except EtoroApiError as exc:
                lookup_error = f"{type(exc).__name__}: {exc}"
            else:
                matched_id = _open_position_id_for_order(round_positions, order_id)
                if matched_id is not None:
                    open_rate = _open_rate_from_portfolio(round_positions, matched_id)
                    return PositionResolutionResult(
                        position_id=matched_id,
                        method="position_order_id",
                        open_rate=open_rate,
                        lookup_status=lookup_status,
                        lookup_error=lookup_error,
                    )

            wait_between_rounds()

    return PositionResolutionResult(
        position_id=None,
        method=None,
        ambiguous=False,
        unresolved_reason="not_visible",
        lookup_status=lookup_status,
        lookup_error=lookup_error,
    )


def _open_position_id_for_order(
    broker_positions: tuple[BrokerOpenPosition, ...],
    order_id: int,
) -> int | None:
    candidates = [
        position.position_id
        for position in broker_positions
        if position.order_id == order_id
    ]
    if len(candidates) == 1:
        return candidates[0]
    return None


def _open_rate_from_portfolio(
    broker_positions: tuple[BrokerOpenPosition, ...],
    position_id: int,
) -> float | None:
    for position in broker_positions:
        if position.position_id == position_id:
            return position.open_rate
    return None


def _is_order_lookup_not_found_error(exc: EtoroApiError) -> bool:
    message = str(exc).lower()
    return "404" in message or "not found" in message


def redact_response_for_log(response: Mapping[str, Any]) -> str:
    """Serialize a broker response for audit logs with secrets redacted."""
    return json.dumps(_redact_value(response), separators=(",", ":"), sort_keys=True)


def position_id_from_open_response(response: Mapping[str, Any]) -> int | None:
    """Return the broker ``positionID`` from a market-open POST response, if present."""
    order_for_open = response.get("orderForOpen")
    if isinstance(order_for_open, Mapping):
        position_id = _position_id_from_open_container(order_for_open)
        if position_id is not None:
            return position_id
    return _position_id_from_open_container(response)


def _position_id_from_open_container(container: Mapping[str, Any]) -> int | None:
    position_id = _position_id(container)
    if position_id is not None:
        return position_id

    for key in ("position", "orderForOpenPosition", "openPosition"):
        nested = container.get(key)
        if isinstance(nested, Mapping):
            position_id = _position_id(nested)
            if position_id is not None:
                return position_id

    for key in ("positions", "positionExecutions"):
        items = container.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            position_id = _position_id(item)
            if position_id is not None:
                return position_id

    order = container.get("order")
    if isinstance(order, Mapping):
        position_id = _position_id(order)
        if position_id is not None:
            return position_id
        return _position_id_from_open_container(order)

    return None


def _position_id(position: Mapping[str, Any]) -> int | None:
    for key in ("positionID", "positionId", "position_id", "id"):
        value = position.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.isdigit():
                return int(stripped)
    return None


def _order_id(container: Mapping[str, Any]) -> int | None:
    for key in ("orderID", "orderId", "order_id", "id"):
        value = container.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.isdigit():
                return int(stripped)
    return None


def _optional_positive_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not number > 0:
        return None
    return number


def _is_secret_key(key: str) -> bool:
    lowered = key.casefold()
    return (
        "secret" in lowered
        or "token" in lowered
        or lowered.endswith("key")
        or lowered in {"authorization", "password"}
    )


def _redact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): "<redacted>" if _is_secret_key(str(key)) else _redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


def _position_instrument_id(position: Mapping[str, Any]) -> int | None:
    for key in ("instrumentID", "instrumentId", "instrument_id"):
        value = position.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
    return None


def _is_retryable_http_status(status_code: int) -> bool:
    return status_code in _RETRYABLE_HTTP_STATUS_CODES


def _read_retry_delay_seconds(
    attempt: int,
    random_uniform: Callable[[float, float], float],
) -> float:
    base = DEFAULT_READ_RETRY_BASE_DELAY_SECONDS * (2**attempt)
    return base + random_uniform(0.0, base * 0.25)


def _response_error_message(response: httpx.Response) -> str:
    message = f"eToro API request failed with HTTP {response.status_code}."
    try:
        data = response.json()
    except ValueError:
        return message
    if not isinstance(data, Mapping):
        return message

    error_code = data.get("errorCode")
    error_message = data.get("errorMessage") or data.get("message")
    details = []
    if error_code:
        details.append(str(error_code))
    if error_message:
        details.append(str(error_message))
    if not details:
        return message
    return f"{message} {' - '.join(details)}"
