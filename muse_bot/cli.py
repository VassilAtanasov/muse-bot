"""Console entry point: muse-bot."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from muse_bot.buy_the_dip.activation import parse_activation_phrase
from muse_bot.buy_the_dip.config import load_buy_the_dip_config
from muse_bot.buy_the_dip.constants import DEFAULT_CONFIG_PATH
from muse_bot.buy_the_dip.live import assess_live_activation
from muse_bot.buy_the_dip.live_check import run_live_check
from muse_bot.buy_the_dip.live_ops import (
    start_live_campaign,
    stop_live_campaigns,
    tick_all_live_campaigns,
)
from muse_bot.buy_the_dip.persistence import (
    ensure_buy_the_dip_schema,
    list_live_campaign_ids,
    load_campaign,
)
from muse_bot.run_daemon import run_buy_the_dip_daemon
from muse_bot.storage import DEFAULT_DB_PATH, TradingStore


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    return _dispatch(args)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="muse-bot", description="Buy the Dip for Muse Bot")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("live-check", help="read-only portfolio + activation gate")

    phrase = sub.add_parser("phrase", help="parse activation phrase (dry run)")
    phrase.add_argument("text", help='e.g. "start 100 buy the dip SPX500 TP 6950"')

    start = sub.add_parser("start", help="start a live campaign")
    start.add_argument("phrase_parts", nargs=argparse.REMAINDER, help="activation phrase tokens")
    start.add_argument("--at", help="ISO-8601 activation time (default: now)")
    start.add_argument("--live", action="store_true", help="required to arm live trading")

    stop = sub.add_parser(
        "stop",
        help="halt adding legs on active live campaigns (does not close broker positions)",
    )
    stop.add_argument(
        "campaign_id",
        nargs="?",
        default=None,
        help="optional campaign id to stop",
    )
    stop.add_argument(
        "--campaign-id",
        dest="campaign_id_flag",
        default=None,
        help="campaign id to stop (alternative to positional)",
    )
    stop.add_argument(
        "--symbol",
        default=None,
        help="only stop campaigns for this symbol",
    )

    sub.add_parser("status", help="show active campaigns and latest stream quotes")

    run = sub.add_parser("run", help="daemon: WebSocket stream + live ticks")
    run.add_argument("--heartbeat", type=Path, default=Path(".muse-bot/heartbeat.json"))
    run.add_argument("--event-log", type=Path, default=Path(".muse-bot/events.jsonl"))
    run.add_argument(
        "--ws-user-key-env",
        help="override user key env (default ETORO_BUY_THE_DIP_USER_KEY or ETORO_UTILITY_USER_KEY)",
    )
    run.add_argument(
        "--run-seconds",
        type=float,
        help="exit after N seconds (tests)",
    )

    sub.add_parser("tick", help="single tick pass (uses streamed quotes in DB)")
    return parser


def _dispatch(args: argparse.Namespace) -> int:
    env = _sanitized_environ()
    cfg = load_buy_the_dip_config(args.config)
    store = TradingStore(args.db_path)
    ensure_buy_the_dip_schema(store)

    if args.command == "live-check":
        print(run_live_check(cfg=cfg, environ=env))
        decision = assess_live_activation(cfg)
        print("")
        print("Live activation assessment:")
        for reason in decision.reasons:
            print(f"  - {reason}")
        print(f"allowed={decision.allowed}")
        return 0

    if args.command == "phrase":
        intent = parse_activation_phrase(args.text, activation_time=datetime.now(UTC))
        print(intent)
        return 0

    if args.command == "start":
        if not args.live:
            print("Refusing start without --live (config flags must also allow trading).", file=sys.stderr)
            return 1
        phrase = " ".join(args.phrase_parts).strip()
        if not phrase:
            print("Missing activation phrase.", file=sys.stderr)
            return 1
        when = (
            datetime.fromisoformat(args.at.replace("Z", "+00:00")).astimezone(UTC)
            if args.at
            else datetime.now(UTC)
        )
        print(
            start_live_campaign(
                store=store,
                cfg=cfg,
                environ=env,
                phrase=phrase,
                activation_time=when,
                run_initial_tick=False,
            )
        )
        return 0

    if args.command == "stop":
        campaign_id = args.campaign_id_flag or args.campaign_id
        print(
            stop_live_campaigns(
                store=store,
                campaign_id=campaign_id,
                symbol=args.symbol,
            )
        )
        return 0

    if args.command == "status":
        lines: list[str] = []
        instrument_ids: set[int] = set()
        for campaign_id in list_live_campaign_ids(store):
            state = load_campaign(store, campaign_id)
            if state is None:
                continue
            if state.instrument_id is not None:
                instrument_ids.add(int(state.instrument_id))
            halt = state.halt_reason or "-"
            lines.append(
                f"{campaign_id} symbol={state.symbol} active={state.is_active()} "
                f"entry_enabled={state.entry_enabled} halt_reason={halt} "
                f"instrument_id={state.instrument_id} tp={state.tp_level:g}"
            )
        if not lines:
            lines.append("no campaigns")
        for iid in sorted(instrument_ids):
            rate = store.get_latest_stream_rate(iid)
            if rate:
                lines.append(
                    f"quote instrument={iid} bid={rate.bid:g} ask={rate.ask:g} "
                    f"ts={rate.timestamp}"
                )
        print("\n".join(lines))
        return 0

    if args.command == "tick":
        print(tick_all_live_campaigns(store=store, cfg=cfg, environ=env))
        return 0

    if args.command == "run":
        return run_buy_the_dip_daemon(
            config_path=args.config,
            db_path=args.db_path,
            environ=env,
            heartbeat_path=args.heartbeat,
            event_log_path=args.event_log,
            ws_user_key_env=args.ws_user_key_env,
            run_seconds=args.run_seconds,
        )

    return 1


def _sanitized_environ() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("ETORO_USER_KEY", None)
    return env


if __name__ == "__main__":
    raise SystemExit(main())