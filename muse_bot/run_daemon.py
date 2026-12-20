"""Long-running muse-bot process: WebSocket quotes + Buy the Dip ticks."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from muse_bot.buy_the_dip.config import BuyTheDipConfig, load_buy_the_dip_config
from muse_bot.buy_the_dip.constants import SPX500_INSTRUMENT_ID
from muse_bot.buy_the_dip.live_ops import tick_all_live_campaigns
from muse_bot.buy_the_dip.persistence import (
    ensure_buy_the_dip_schema,
    list_live_campaign_ids,
    load_campaign,
)
from muse_bot.event_log import JsonlEventLog
from muse_bot.quote_freshness import load_quote_freshness_config
from muse_bot.quote_stream.auth import resolve_ws_user_key_env
from muse_bot.quote_stream.ws_client import QuoteStreamSession, ReconnectPolicy
from muse_bot.quote_stream.ws_messages import (
    parse_instrument_rate_message,
    parse_margin_update_rate,
    parse_operation_ack,
)
from muse_bot.quote_stream.ws_real import EtoroWebSocketTransport
from muse_bot.storage import StoredRate, TradingStore

DEFAULT_WS_ENDPOINT = "wss://ws.etoro.com/ws"
DEFAULT_HEARTBEAT_PATH = Path(".muse-bot/heartbeat.json")
DEFAULT_EVENT_LOG_PATH = Path(".muse-bot/events.jsonl")
DEFAULT_TICK_DEBOUNCE_SECONDS = 1.0


def run_buy_the_dip_daemon(
    *,
    config_path: Path | None = None,
    db_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    heartbeat_path: Path = DEFAULT_HEARTBEAT_PATH,
    event_log_path: Path = DEFAULT_EVENT_LOG_PATH,
    ws_endpoint: str = DEFAULT_WS_ENDPOINT,
    ws_user_key_env: str | None = None,
    run_seconds: float | None = None,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
) -> int:
    """Hold WebSocket open, persist streamed rates, evaluate ticks on fresh quotes."""
    env = dict(environ or os.environ)
    _scrub_retired_key(env)
    cfg = load_buy_the_dip_config(config_path)
    quote_cfg = load_quote_freshness_config()
    store = TradingStore(db_path)
    ensure_buy_the_dip_schema(store)
    events = JsonlEventLog(event_log_path)

    user_key_env = resolve_ws_user_key_env(
        environ=env,
        config_override=ws_user_key_env,
    )
    transport = EtoroWebSocketTransport(
        environ=env,
        utility_user_key_env=user_key_env,
        on_reader_exit=lambda: events.emit(
            "stream_disconnect", reason="reader_exit"
        ),
    )
    session = QuoteStreamSession(
        transport,
        endpoint=ws_endpoint,
        reconnect=ReconnectPolicy(),
        sleep_fn=sleep_fn,
    )

    state = _DaemonState()
    deadline = monotonic_fn() + run_seconds if run_seconds is not None else None

    def subscribe_active_instruments() -> None:
        ids = _instrument_ids_for_campaigns(store)
        if SPX500_INSTRUMENT_ID not in ids:
            ids.add(SPX500_INSTRUMENT_ID)
        added = ids - session.subscribed
        if added:
            session.apply_symbol_diff(added, [])
            events.emit("stream_subscribe", instrument_ids=sorted(added))

    while deadline is None or monotonic_fn() < deadline:
        try:
            if not transport.connected:
                events.emit("stream_reconnect_attempt", count=session.reconnect_count + 1)
                session.connect(resubscribe=bool(session.subscribed))
                events.emit("stream_connected", endpoint=ws_endpoint)
                subscribe_active_instruments()
        except Exception as exc:
            events.emit("stream_connect_failed", error=str(exc))
            session.reconnect()
            continue

        subscribe_active_instruments()
        processed_rate = _drain_transport(
            transport=transport,
            session=session,
            store=store,
            events=events,
            cfg=cfg,
            quote_cfg=quote_cfg,
            env=env,
            state=state,
            sleep_fn=sleep_fn,
        )
        _write_heartbeat(
            heartbeat_path,
            transport=transport,
            store=store,
            session=session,
            quote_cfg=quote_cfg,
        )
        if not processed_rate:
            sleep_fn(0.05)
    transport.close()
    return 0


class _DaemonState:
    def __init__(self) -> None:
        self.last_tick_mono: dict[int, float] = {}

    def should_tick(self, instrument_id: int, *, now: float) -> bool:
        last = self.last_tick_mono.get(instrument_id, 0.0)
        if now - last < DEFAULT_TICK_DEBOUNCE_SECONDS:
            return False
        self.last_tick_mono[instrument_id] = now
        return True


def _drain_transport(
    *,
    transport: EtoroWebSocketTransport,
    session: QuoteStreamSession,
    store: TradingStore,
    events: JsonlEventLog,
    cfg: BuyTheDipConfig,
    quote_cfg,
    env: dict[str, str],
    state: _DaemonState,
    sleep_fn,
) -> bool:
    processed = False
    while True:
        frame = transport.receive()
        if frame is None:
            break
        from muse_bot.quote_stream.ws_messages import parse_ws_frame

        for message in parse_ws_frame(frame):
            if message.get("type") == "heartbeat":
                continue
            ok, err = parse_operation_ack(message)
            if err is not None:
                events.emit("stream_operation_error", error=err, message=message)
            if ok and (message.get("operation") == "Authenticate"):
                transport.note_authenticated()
                session.mark_session_stable()
                events.emit("stream_authenticated")

            received_at = datetime.now(UTC).isoformat()
            parsed = parse_instrument_rate_message(message)
            if parsed is None:
                parsed = parse_margin_update_rate(message, received_at=received_at)
            if parsed is None:
                continue

            store.insert_stream_rate(
                StoredRate(
                    instrument_id=parsed.instrument_id,
                    timestamp=parsed.rate_timestamp,
                    bid=parsed.bid,
                    ask=parsed.ask,
                ),
                fetched_at=received_at,
                price_rate_id=parsed.price_rate_id,
            )
            events.emit(
                "stream_quote",
                instrument_id=parsed.instrument_id,
                bid=parsed.bid,
                ask=parsed.ask,
                ts=parsed.rate_timestamp,
            )
            session.mark_session_stable()
            processed = True
            if state.should_tick(parsed.instrument_id, now=time.monotonic()):
                try:
                    tick_all_live_campaigns(
                        store=store,
                        cfg=cfg,
                        environ=env,
                        quote_cfg=quote_cfg,
                    )
                except Exception as exc:
                    events.emit("tick_error", error=str(exc))
        if not transport.connected:
            events.emit("stream_disconnect", reason="transport_down")
            session.reconnect()
            sleep_fn(0)
            break
    return processed


def _instrument_ids_for_campaigns(store: TradingStore) -> set[int]:
    ids: set[int] = set()
    for campaign_id in list_live_campaign_ids(store):
        campaign = load_campaign(store, campaign_id)
        if campaign is None or campaign.instrument_id is None:
            continue
        if campaign.is_active():
            ids.add(int(campaign.instrument_id))
    return ids


def _write_heartbeat(
    path: Path,
    *,
    transport: EtoroWebSocketTransport,
    store: TradingStore,
    session: QuoteStreamSession,
    quote_cfg,
) -> None:
    now = datetime.now(UTC).isoformat()
    campaigns = []
    quotes: dict[str, object] = {}
    for campaign_id in list_live_campaign_ids(store):
        campaign = load_campaign(store, campaign_id)
        if campaign is None:
            continue
        entry = {
            "campaign_id": campaign_id,
            "symbol": campaign.symbol,
            "active": campaign.is_active(),
            "instrument_id": campaign.instrument_id,
        }
        campaigns.append(entry)
        iid = campaign.instrument_id
        if iid is not None and str(iid) not in quotes:
            rate = store.get_latest_stream_rate(iid)
            if rate is not None:
                quotes[str(iid)] = {
                    "bid": rate.bid,
                    "ask": rate.ask,
                    "timestamp": rate.timestamp,
                }

    payload = {
        "updated_at": now,
        "stream": {
            "connected": transport.connected,
            "transport_live": transport.transport_live,
            "authenticated": transport.authenticated,
            "subscribed_instruments": sorted(session.subscribed),
            "reconnect_count": session.reconnect_count,
        },
        "quote_max_age_minutes": quote_cfg.max_quote_age_minutes,
        "latest_quotes": quotes,
        "campaigns": campaigns,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _scrub_retired_key(env: dict[str, str]) -> None:
    env.pop("ETORO_USER_KEY", None)