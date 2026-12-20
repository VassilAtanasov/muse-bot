# muse-bot

Live-only **Buy the Dip** trading bot for [Muse Bot](https://www.meta.com/) (Meta), extracted from TradingBot. It runs as a single Python process with an eToro **WebSocket** quote stream and REST execution—no replay/backtest path.

## Requirements

- Python **3.11+**
- eToro API credentials for a dedicated Buy the Dip book

## Install

```bash
uv pip install -e ".[dev]"
# or: pip install -e ".[dev]"
```

Console script: **`muse-bot`**

## Environment

Set these before live use (never commit `.env`):

| Variable | Required | Description |
|----------|----------|-------------|
| `ETORO_API_KEY` | Yes | eToro public API key |
| `ETORO_BUY_THE_DIP_USER_KEY` | Yes | User key for Buy the Dip portfolio (REST + default WS auth) |
| `ETORO_UTILITY_USER_KEY` | No | If set, used for WebSocket auth instead of the BTD key |
| `ETORO_BUY_THE_DIP_PORTFOLIO_NAME` | No | Overrides `live.portfolio_name` in TOML |

**Do not** set `ETORO_USER_KEY`; the bot strips it and will not fall back to it.

## Configuration

| File | Purpose |
|------|---------|
| `config/buy-the-dip.toml` | Strategy, live caps, portfolio name |
| `config/quote-freshness.toml` | `max_quote_age_minutes` for streamed quotes |

Defaults in git: `campaign.enabled = false` and `live.live_enabled = false` so a fresh clone never trades live.

See [docs/BUY-THE-DIP.md](docs/BUY-THE-DIP.md) for ladder rules and activation phrase grammar.

## Activation phrase

```
start [at <price>] [new] <amount> buy the dip SPX500 TP <tp>
```

```bash
muse-bot phrase "start 500 buy the dip SPX500 TP 6950"
muse-bot start --live "start 500 buy the dip SPX500 TP 6950"
```

## Commands

```bash
muse-bot live-check    # read-only portfolio + config gate
muse-bot status        # campaigns + latest streamed quotes in SQLite
muse-bot run           # daemon: wss://ws.etoro.com/ws + ticks + heartbeat + JSONL log
muse-bot tick          # one evaluation pass (quotes must come from the stream / DB)
```

### Running on Muse Bot

1. Enable `campaign.enabled` and `live.live_enabled` in `config/buy-the-dip.toml` only after `live-check` passes.
2. Start the daemon: `muse-bot run` (keeps one WebSocket and evaluates ticks on fresh quotes).
3. Monitor:
   - **Heartbeat:** `.muse-bot/heartbeat.json` (stream status, quotes, campaigns)
   - **Events:** `.muse-bot/events.jsonl` (opens, closes, disconnects, stream quotes)
4. SQLite state: `.muse-bot/muse-bot.sqlite` (override with `--db-path`).

### Quote stream behavior

- Quotes arrive only via **WebSocket** (`websockets==15.0.1`), persisted to `stream_rate_snapshots`.
- If the socket is disconnected/reconnecting or the latest quote is older than `max_quote_age_minutes`, trading actions are **skipped** (logged); there is **no** REST quote fallback.
- Auto-reconnect uses exponential backoff (see `QuoteStreamSession`).

## Tests

```bash
python3 -m pytest
python3 -m ruff check muse_bot tests
```

## License

Same as the upstream TradingBot project; use at your own risk. Live trading can lose money.