"""eToro websocket message helpers (no network)."""

from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from muse_bot.storage import parse_api_datetime

RateTimestampSource = Literal["server", "last_execution", "receive_time"]

_MARGIN_UPDATE_FIELD_NAMES = frozenset(
    {
        "AskDiscounted",
        "BidDiscounted",
        "LastExecution",
        "NewUnitMargin",
        "UnitMarginAsk",
        "UnitMarginAskDiscounted",
        "UnitMarginBid",
        "UnitMarginBidDiscounted",
    }
)


@dataclass(frozen=True)
class ParsedInstrumentRate:
    instrument_id: int
    bid: float
    ask: float
    rate_timestamp: str
    price_rate_id: str | None = None
    timestamp_source: RateTimestampSource = "server"


def subscribe_message(
    instrument_ids: list[int], *, snapshot: bool = True
) -> dict[str, Any]:
    topics = [f"instrument:{instrument_id}" for instrument_id in instrument_ids]
    return {
        "id": str(uuid.uuid4()),
        "operation": "Subscribe",
        "data": {"topics": topics, "snapshot": snapshot},
    }


def unsubscribe_message(instrument_ids: list[int]) -> dict[str, Any]:
    topics = [f"instrument:{instrument_id}" for instrument_id in instrument_ids]
    return {
        "id": str(uuid.uuid4()),
        "operation": "Unsubscribe",
        "data": {"topics": topics},
    }


def authenticate_message(*, user_key: str, api_key: str) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "operation": "Authenticate",
        "data": {"userKey": user_key, "apiKey": api_key},
    }


def parse_ws_frame(payload: bytes | str) -> list[dict[str, Any]]:
    if isinstance(payload, bytes):
        if payload == b"\x00" or payload == b"":
            return [{"type": "heartbeat"}]
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            return [{"type": "binary", "raw_len": len(payload)}]
    text = payload.strip()
    if not text:
        return []
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return [{"type": "parse_error", "text": text[:500]}]
        if isinstance(parsed, dict):
            messages = parsed.get("messages")
            if isinstance(messages, list) and messages:
                expanded = [item for item in messages if isinstance(item, dict)]
                if expanded:
                    return expanded
            return [parsed]
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    return [{"type": "unknown", "text": text}]


def parse_operation_ack(message: dict[str, Any]) -> tuple[bool, str | None]:
    """Return (ok, error_message) for Subscribe/Authenticate responses."""
    operation = message.get("operation") or message.get("Operation")
    if operation not in {"Subscribe", "Unsubscribe", "Authenticate"}:
        return True, None
    success = message.get("success")
    if success is False:
        err = message.get("errorMessage") or message.get("ErrorMessage")
        if isinstance(err, str) and err.strip():
            return False, err.strip()
        return False, f"{operation} failed"
    if (
        isinstance(message.get("type"), str)
        and "notauthenticated" in message["type"].casefold()
    ):
        return False, "SessionNotAuthenticated"
    return True, None


def parse_instrument_rate_message(
    message: dict[str, Any],
) -> ParsedInstrumentRate | None:
    message_type = message.get("type") or message.get("Type")
    topic = message.get("topic") or message.get("Topic")
    topic_instrument = (
        instrument_id_from_topic(topic) if isinstance(topic, str) else None
    )

    if message_type == "Trading.Instrument.Rate":
        data = _load_rate_content_dict(message)
        if data is None:
            return None
        instrument = _first_int(data, "InstrumentID", "instrumentId", "InstrumentId")
        if instrument is None:
            instrument = topic_instrument
    elif topic_instrument is not None:
        data = _load_rate_content_dict(message)
        if data is None:
            return None
        instrument = _first_int(data, "InstrumentID", "instrumentId", "InstrumentId")
        if instrument is None:
            instrument = topic_instrument
    else:
        return None

    bid = _first_float(data, "Bid", "bid")
    ask = _first_float(data, "Ask", "ask")
    ts = _first_str(data, "Date", "date", "Timestamp", "timestamp")
    price_rate_id = _first_str(data, "PriceRateID", "priceRateId")
    if instrument is None or bid is None or ask is None or ts is None:
        return None
    return ParsedInstrumentRate(
        instrument_id=instrument,
        bid=bid,
        ask=ask,
        rate_timestamp=ts,
        price_rate_id=price_rate_id,
        timestamp_source="server",
    )


def is_margin_update_rate_frame(message: dict[str, Any]) -> bool:
    """Trading.Instrument.Rate with bid/ask, margin fields, and no server Date/Timestamp."""
    message_type = message.get("type") or message.get("Type")
    if message_type != "Trading.Instrument.Rate":
        return False
    data = _load_rate_content_dict(message)
    if data is None:
        return False
    if _first_str(data, "Date", "date", "Timestamp", "timestamp") is not None:
        return False
    bid = _first_float(data, "Bid", "bid")
    ask = _first_float(data, "Ask", "ask")
    if bid is None or ask is None:
        return False
    return _content_has_margin_update_fields(data)


def parse_margin_update_rate(
    message: dict[str, Any], *, received_at: str
) -> ParsedInstrumentRate | None:
    if not is_margin_update_rate_frame(message):
        return None
    topic = message.get("topic") or message.get("Topic")
    topic_instrument = (
        instrument_id_from_topic(topic) if isinstance(topic, str) else None
    )
    data = _load_rate_content_dict(message)
    assert data is not None
    instrument = _first_int(data, "InstrumentID", "instrumentId", "InstrumentId")
    if instrument is None:
        instrument = topic_instrument
    bid = _first_float(data, "Bid", "bid")
    ask = _first_float(data, "Ask", "ask")
    if instrument is None or bid is None or ask is None:
        return None
    price_rate_id = _first_str(data, "PriceRateID", "priceRateId")
    last_execution = _first_str(data, "LastExecution", "lastExecution")
    parsed_ts = (
        _coerce_market_timestamp(last_execution) if last_execution is not None else None
    )
    if parsed_ts is not None:
        return ParsedInstrumentRate(
            instrument_id=instrument,
            bid=bid,
            ask=ask,
            rate_timestamp=parsed_ts,
            price_rate_id=price_rate_id,
            timestamp_source="last_execution",
        )
    return ParsedInstrumentRate(
        instrument_id=instrument,
        bid=bid,
        ask=ask,
        rate_timestamp=received_at,
        price_rate_id=price_rate_id,
        timestamp_source="receive_time",
    )


def _content_has_margin_update_fields(data: dict[str, Any]) -> bool:
    for key in data:
        if key in _MARGIN_UPDATE_FIELD_NAMES:
            return True
        if isinstance(key, str) and key.startswith("UnitMargin"):
            return True
    return False


def _coerce_market_timestamp(raw: str) -> str | None:
    stripped = raw.strip()
    if not stripped:
        return None
    if any(token in stripped for token in ("T", "-", "+", "Z", ":")):
        try:
            moment = parse_api_datetime(stripped)
        except (TypeError, ValueError):
            return None
        return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    try:
        float(stripped)
    except ValueError:
        return None
    return None


def instrument_id_from_topic(topic: str) -> int | None:
    lowered = topic.strip().casefold()
    if not lowered.startswith("instrument:"):
        return None
    suffix = topic.strip().split(":", 1)[1]
    return _first_int_from_scalar(suffix)


def _load_rate_content_dict(message: dict[str, Any]) -> dict[str, Any] | None:
    content = message.get("content") or message.get("Content")
    if isinstance(content, dict):
        return content
    if isinstance(content, str):
        try:
            loaded = json.loads(content)
        except json.JSONDecodeError:
            return None
        if isinstance(loaded, dict):
            return loaded
    return None


def candle_topic(instrument_id: int) -> str:
    return f"candle:{instrument_id}"


def is_margin_conversion_frame(message: dict[str, Any]) -> bool:
    """Discounted / conversion-only instrument pushes (not tradable bid/ask)."""
    if parse_instrument_rate_message(message) is not None:
        return False
    data = _load_rate_content_dict(message)
    if data is None:
        return False
    has_conversion = (
        _first_float(
            data,
            "ConversionRate",
            "conversionRate",
            "ConversionRateAsk",
            "conversionRateAsk",
            "ConversionRateBid",
            "conversionRateBid",
            "BidDiscounted",
            "bidDiscounted",
            "AskDiscounted",
            "askDiscounted",
            "Discounted",
            "discounted",
        )
        is not None
    )
    has_bid = _first_float(data, "Bid", "bid") is not None
    has_ask = _first_float(data, "Ask", "ask") is not None
    return has_conversion and not has_bid and not has_ask


def is_priceless_rate_update(message: dict[str, Any]) -> bool:
    """Heartbeats with Date + PriceRateID but no bid/ask (metadata-only pushes)."""
    if parse_instrument_rate_message(message) is not None:
        return False
    topic = message.get("topic") or message.get("Topic")
    if not isinstance(topic, str) or not topic.casefold().startswith("instrument:"):
        return False
    data = _load_rate_content_dict(message)
    if data is None:
        return False
    has_id = _first_str(data, "PriceRateID", "priceRateId") is not None
    has_bid = _first_float(data, "Bid", "bid") is not None
    has_ask = _first_float(data, "Ask", "ask") is not None
    return has_id and not has_bid and not has_ask


def classify_smoke_message(message: dict[str, Any]) -> str:
    if message.get("type") == "heartbeat":
        return "heartbeat"
    if message.get("type") in {"parse_error", "unknown", "binary"}:
        return "unparsed"
    operation = message.get("operation") or ""
    if operation in {"Subscribe", "Unsubscribe", "Authenticate"}:
        if message.get("success") is False:
            return "ack_error"
        return "ack"
    if parse_instrument_rate_message(message) is not None:
        return "rate"
    if is_margin_update_rate_frame(message):
        return "margin_update_rate"
    if is_margin_conversion_frame(message):
        return "margin_conversion"
    if is_priceless_rate_update(message):
        return "priceless_rate"
    return "unparsed"


def _first_int(data: dict[str, Any], *keys: str) -> int | None:
    for key in keys:
        raw = data.get(key)
        parsed = _first_int_from_scalar(raw)
        if parsed is not None:
            return parsed
    return None


def _first_int_from_scalar(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float) and raw.is_integer():
        return int(raw)
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            as_float = float(stripped)
        except ValueError:
            return None
        if as_float.is_integer():
            return int(as_float)
    return None


def _first_float(data: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        raw = data.get(key)
        if isinstance(raw, bool):
            continue
        if isinstance(raw, (int, float)):
            value = float(raw)
        elif isinstance(raw, str):
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                value = float(stripped)
            except ValueError:
                continue
        else:
            continue
        if math.isfinite(value):
            return value
    return None


def _first_str(data: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        raw = data.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None
