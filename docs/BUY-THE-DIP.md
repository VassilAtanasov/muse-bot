# Buy the Dip (live-only, SPX500)

Python package: `muse_bot`. Configuration: `config/buy-the-dip.toml` (`enabled = false`, `live_enabled = false` by default).

## Strategy summary

- Long-only compound **−0.5%** down-steps from P0; frozen campaign TP on every leg.
- Deeper leg notional scales as `base × notional_growth^down_index` (default **1.10**).
- Re-armed down rungs use at most `(1 - dip.new_rung_cap_reserve_fraction)` of `live.max_open_long_notional_usd` (default **50%**).
- Live entries use **streamed** bid/ask only (`wss://ws.etoro.com/ws`). If the socket is down or the latest quote is older than `max_quote_age_minutes`, the bot **pauses** opens/closes (logs reason) until fresh stream quotes return.
- REST `EtoroClient` is used for `live-check`, instrument resolution, portfolio reconciliation, and orders (including native broker TP).

## Activation phrase

```
start [at <price>] [new] <amount> buy the dip SPX500 TP <tp>
```

Examples:

```bash
muse-bot phrase "start 100 buy the dip SPX500 TP 6950"
muse-bot start --live "start 100 buy the dip SPX500 TP 6950"
```

Live minimum notional per leg (including the start amount from the phrase) defaults to **$100** (`live.min_leg_notional_usd`). Amounts below that are rejected at `start`.

## CLI

```bash
muse-bot live-check
muse-bot stop [--symbol SYMBOL] [<campaign-id>]
muse-bot status
muse-bot run          # single process: WebSocket + ticks + heartbeat + JSONL events
muse-bot tick         # one-shot tick (stream quotes must already be in the DB)
```

### Stop vs supersede

- **`muse-bot stop`** sets `entry_enabled=false` and `halt_reason=manual_stop` on matching live campaigns. Already-placed eToro positions are **not** closed; they remain tracked for reconciliation. `place_pending` legs with no broker id are removed so they cannot fire on a later tick. Works with `live_enabled=false` and without fresh stream quotes.
- **`muse-bot start --live`** supersedes **every** other live campaign that is still adding (`entry_enabled=true`), regardless of symbol, with `halt_reason=superseded` and the same unplaced-leg cleanup. Superseded campaign ids appear in the start command output.

Heartbeat: `.muse-bot/heartbeat.json`  
Events: `.muse-bot/events.jsonl`

## Environment

| Variable | Purpose |
|----------|---------|
| `ETORO_API_KEY` | API key (REST + WebSocket auth) |
| `ETORO_BUY_THE_DIP_USER_KEY` | Trading user key (default for WebSocket auth) |
| `ETORO_UTILITY_USER_KEY` | Optional override for WebSocket auth only |
| `ETORO_BUY_THE_DIP_PORTFOLIO_NAME` | Optional portfolio name override |

`ETORO_USER_KEY` is **never** read; remove it from the environment before running.

## Quote freshness

`config/quote-freshness.toml` → `[quote_freshness] max_quote_age_minutes` (default **3**). No REST quote fallback and no candle fallback in muse-bot.