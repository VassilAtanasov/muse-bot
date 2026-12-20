"""WebSocket streaming, phrase parsing, and muse-bot run lifecycle."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from muse_bot.buy_the_dip.activation import parse_activation_phrase
from muse_bot.buy_the_dip.config import load_buy_the_dip_config
from muse_bot.buy_the_dip.live_ops import tick_all_live_campaigns
from muse_bot.buy_the_dip.persistence import ensure_buy_the_dip_schema
from muse_bot.quote_freshness import fresh_price, load_quote_freshness_config
from muse_bot.quote_stream.auth import resolve_ws_user_key_env
from muse_bot.quote_stream.ws_client import MockWebSocketTransport, ReconnectPolicy
from muse_bot.run_daemon import run_buy_the_dip_daemon
from muse_bot.storage import StoredRate, TradingStore


def test_activation_phrase_variants() -> None:
    when = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    cases = [
        "start 500 buy the dip SPX500 TP 6950",
        "start at 6900 500 buy the dip SPX500 TP 6950",
        "start 500 at 6900 buy the dip SPX500 TP 6950",
        "start new 500 buy the dip SPX500 TP 6950",
    ]
    for text in cases:
        intent = parse_activation_phrase(text, activation_time=when)
        assert intent.symbol == "SPX500"
        assert intent.start_amount_usd == 500.0
        assert intent.tp_level == 6950.0


def test_fresh_price_uses_stream_only_no_candle_fallback(tmp_path: Path) -> None:
    store = TradingStore(tmp_path / "q.sqlite")
    evaluated = datetime.now(UTC).isoformat()
    quote_cfg = load_quote_freshness_config()
    assert (
        fresh_price(
            store,
            instrument_id=27,
            symbol="SPX500",
            evaluated_at=evaluated,
            rate=None,
            max_quote_age_minutes=quote_cfg.max_quote_age_minutes,
            allow_candle_fallback=False,
        )
        is None
    )
    store.insert_stream_rate(
        StoredRate(
            instrument_id=27,
            timestamp=evaluated,
            bid=6900.0,
            ask=6900.1,
        ),
        fetched_at=evaluated,
    )
    fresh = fresh_price(
        store,
        instrument_id=27,
        symbol="SPX500",
        evaluated_at=evaluated,
        rate=store.get_latest_stream_rate(27),
        max_quote_age_minutes=quote_cfg.max_quote_age_minutes,
        allow_candle_fallback=False,
    )
    assert fresh is not None
    assert fresh.bid == 6900.0


def test_stale_stream_pauses_tick_without_rest_quote_lookup(
    monkeypatch, tmp_path: Path
) -> None:
    from unittest.mock import MagicMock

    from muse_bot.buy_the_dip.campaign_bootstrap import new_paper_campaign
    from muse_bot.buy_the_dip.persistence import upsert_campaign

    store = TradingStore(tmp_path / "stale.sqlite")
    ensure_buy_the_dip_schema(store)
    cfg = load_buy_the_dip_config()
    cfg = cfg.__class__(**{**cfg.__dict__, "enabled": True, "live_enabled": True})
    when = datetime(2026, 6, 1, tzinfo=UTC)
    state = new_paper_campaign(
        phrase="t",
        symbol="SPX500",
        activation_time=when,
        p0=6900.0,
        start_amount_usd=500.0,
        tp_level=7000.0,
        instrument_id=27,
        config=cfg,
    )
    state.live_mode = True
    upsert_campaign(store, state)

    old = datetime(2020, 1, 1, tzinfo=UTC).isoformat()
    store.insert_stream_rate(
        StoredRate(instrument_id=27, timestamp=old, bid=1.0, ask=1.1),
        fetched_at=old,
    )
    monkeypatch.setattr(
        "muse_bot.buy_the_dip.live_ops.reconcile_buy_the_dip_portfolio",
        lambda *_a, **_k: type("R", (), {"ok": True, "problems": (), "notices": ()})(),
    )
    out = tick_all_live_campaigns(
        store=store,
        cfg=cfg,
        environ={"ETORO_API_KEY": "k", "ETORO_BUY_THE_DIP_USER_KEY": "u"},
        client=MagicMock(),
    )
    assert "blocked" in out
    assert "stream quote" in out or "stale" in out.lower()


def test_reconnect_backoff_increases() -> None:
    policy = ReconnectPolicy(initial_backoff_seconds=1.0, max_backoff_seconds=8.0)
    sleeps = [policy.next_sleep() for _ in range(4)]
    assert sleeps == [1.0, 2.0, 4.0, 8.0]
    policy.reset()
    assert policy.next_sleep() == 1.0


def test_ws_user_key_resolution_defaults_to_buy_the_dip() -> None:
    env = {"ETORO_API_KEY": "a", "ETORO_BUY_THE_DIP_USER_KEY": "b"}
    assert resolve_ws_user_key_env(environ=env) == "ETORO_BUY_THE_DIP_USER_KEY"
    assert resolve_ws_user_key_env(
        environ={**env, "ETORO_UTILITY_USER_KEY": "u"}
    ) == "ETORO_UTILITY_USER_KEY"


def test_run_daemon_writes_heartbeat_and_events(tmp_path: Path) -> None:
    transport = MockWebSocketTransport()
    heartbeat = tmp_path / "hb.json"
    events = tmp_path / "ev.jsonl"
    frame = json.dumps(
        {
            "type": "Trading.Instrument.Rate",
            "topic": "instrument:27",
            "content": {
                "InstrumentID": 27,
                "Bid": 6900.0,
                "Ask": 6900.2,
                "Date": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            },
        }
    )
    transport.inbox.append(frame)

    class _FastTransport(MockWebSocketTransport):
        authenticated = False

        def connect(self, endpoint: str) -> None:
            super().connect(endpoint)
            self.connected = True

        @property
        def transport_live(self) -> bool:
            return self.connected

        def note_authenticated(self) -> None:
            self.authenticated = True

    with patch("muse_bot.run_daemon.EtoroWebSocketTransport") as cls:
        inst = _FastTransport()
        inst.inbox = transport.inbox
        cls.return_value = inst

        rc = run_buy_the_dip_daemon(
            db_path=tmp_path / "run.sqlite",
            environ={
                "ETORO_API_KEY": "api",
                "ETORO_BUY_THE_DIP_USER_KEY": "user",
            },
            heartbeat_path=heartbeat,
            event_log_path=events,
            run_seconds=0.3,
        )
    assert rc == 0
    assert heartbeat.is_file()
    payload = json.loads(heartbeat.read_text(encoding="utf-8"))
    assert "stream" in payload
    assert events.is_file()
    assert "stream_quote" in events.read_text(encoding="utf-8")