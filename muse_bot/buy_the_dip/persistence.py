"""SQLite persistence for buy-the-dip campaigns."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from muse_bot.buy_the_dip.accounts import normalize_campaign_account
from muse_bot.buy_the_dip.constants import ACCOUNT_BUY_THE_DIP
from muse_bot.buy_the_dip.state import CampaignPosition, CampaignState
from muse_bot.storage import TradingStore

_CAMPAIGN_LIVE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("live_mode", "INTEGER NOT NULL DEFAULT 0"),
    ("account", "TEXT"),
)
_POSITION_BROKER_COLUMNS: tuple[tuple[str, str], ...] = (
    ("broker_position_id", "INTEGER"),
    ("broker_order_id", "INTEGER"),
    ("broker_unresolved", "INTEGER NOT NULL DEFAULT 0"),
    ("place_request_id", "TEXT"),
    ("place_pending", "INTEGER NOT NULL DEFAULT 0"),
)


def _campaign_account_sql(column: str = "account") -> str:
    return f"COALESCE({column}, '{ACCOUNT_BUY_THE_DIP}')"


def ensure_buy_the_dip_schema(store: TradingStore) -> None:
    with store._connect() as connection:
        _create_tables(connection)


def _create_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS buy_the_dip_campaigns (
            campaign_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            instrument_id INTEGER,
            p0 REAL NOT NULL,
            t0 TEXT NOT NULL,
            entry_enabled INTEGER NOT NULL,
            halt_reason TEXT,
            halt_time TEXT,
            tp_level REAL NOT NULL,
            tp_source TEXT NOT NULL,
            entry_expires_at TEXT NOT NULL,
            start_amount_usd REAL NOT NULL,
            state_json TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS buy_the_dip_positions (
            campaign_id TEXT NOT NULL,
            leg_index INTEGER NOT NULL,
            rung INTEGER NOT NULL,
            notional_usd REAL NOT NULL,
            entry_time TEXT NOT NULL,
            entry_price REAL NOT NULL,
            size REAL NOT NULL,
            closed INTEGER NOT NULL,
            exit_time TEXT,
            exit_price REAL,
            exit_reason TEXT,
            leg_kind TEXT,
            PRIMARY KEY (campaign_id, leg_index)
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS buy_the_dip_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            event TEXT NOT NULL,
            payload_json TEXT NOT NULL
        )
        """
    )
    _ensure_columns(connection, "buy_the_dip_campaigns", _CAMPAIGN_LIVE_COLUMNS)
    _ensure_columns(connection, "buy_the_dip_positions", _POSITION_BROKER_COLUMNS)
    connection.commit()


def _ensure_columns(
    connection: sqlite3.Connection,
    table: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    existing = {
        row[1] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    for name, decl in columns:
        if name not in existing:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _campaign_meta(state: CampaignState) -> dict[str, object]:
    return {
        "notional_growth": state.notional_growth,
        "down_step_pct": state.down_step_pct,
        "consumed_rungs": sorted(state.consumed_rungs),
        "ever_filled_down_rungs": sorted(state.ever_filled_down_rungs),
        "max_down_step_reached": state.max_down_step_reached,
        "new_rung_cap_reserve_fraction": state.new_rung_cap_reserve_fraction,
        "down_entry_reversal_pct": state.down_entry_reversal_pct,
        "rearm_window_rungs": state.rearm_window_rungs,
        "spread_half": state.spread_half,
        "down_armed_rung": state.down_armed_rung,
        "down_armed_level": state.down_armed_level,
        "down_armed_low_ask": state.down_armed_low_ask,
        "down_armed_notional_usd": state.down_armed_notional_usd,
        "down_armed_at": (
            state.down_armed_at.isoformat() if state.down_armed_at else None
        ),
        "down_armed_leg_kind": state.down_armed_leg_kind,
    }


def _load_meta(meta: dict[str, object], state: CampaignState) -> None:
    state.notional_growth = float(meta.get("notional_growth", state.notional_growth))
    state.down_step_pct = float(meta.get("down_step_pct", state.down_step_pct))
    state.consumed_rungs = {int(x) for x in meta.get("consumed_rungs", [])}
    state.ever_filled_down_rungs = {
        int(x) for x in meta.get("ever_filled_down_rungs", [])
    }
    state.max_down_step_reached = int(meta.get("max_down_step_reached", 0))
    state.new_rung_cap_reserve_fraction = float(
        meta.get(
            "new_rung_cap_reserve_fraction",
            state.new_rung_cap_reserve_fraction,
        )
    )
    state.down_entry_reversal_pct = float(
        meta.get("down_entry_reversal_pct", state.down_entry_reversal_pct)
    )
    state.rearm_window_rungs = int(
        meta.get("rearm_window_rungs", state.rearm_window_rungs)
    )
    state.spread_half = float(meta.get("spread_half", 0.0))
    state.down_armed_rung = meta.get("down_armed_rung")
    if state.down_armed_rung is not None:
        state.down_armed_rung = int(state.down_armed_rung)
    state.down_armed_level = meta.get("down_armed_level")
    if state.down_armed_level is not None:
        state.down_armed_level = float(state.down_armed_level)
    state.down_armed_low_ask = meta.get("down_armed_low_ask")
    if state.down_armed_low_ask is not None:
        state.down_armed_low_ask = float(state.down_armed_low_ask)
    state.down_armed_notional_usd = meta.get("down_armed_notional_usd")
    if state.down_armed_notional_usd is not None:
        state.down_armed_notional_usd = float(state.down_armed_notional_usd)
    armed_at = meta.get("down_armed_at")
    state.down_armed_at = datetime.fromisoformat(str(armed_at)) if armed_at else None
    leg_kind = meta.get("down_armed_leg_kind")
    state.down_armed_leg_kind = str(leg_kind) if leg_kind is not None else None


_UPSERT_POSITION_SQL = """
INSERT INTO buy_the_dip_positions (
    campaign_id, leg_index, rung, notional_usd, entry_time,
    entry_price, size, closed, exit_time, exit_price, exit_reason,
    leg_kind, broker_position_id, broker_order_id, broker_unresolved,
    place_request_id, place_pending
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(campaign_id, leg_index) DO UPDATE SET
    rung = excluded.rung,
    notional_usd = excluded.notional_usd,
    entry_time = excluded.entry_time,
    entry_price = excluded.entry_price,
    size = excluded.size,
    closed = excluded.closed,
    exit_time = excluded.exit_time,
    exit_price = excluded.exit_price,
    exit_reason = excluded.exit_reason,
    leg_kind = excluded.leg_kind,
    broker_position_id = excluded.broker_position_id,
    broker_order_id = excluded.broker_order_id,
    broker_unresolved = excluded.broker_unresolved,
    place_request_id = excluded.place_request_id,
    place_pending = excluded.place_pending
"""


def _position_values(campaign_id: str, pos: CampaignPosition) -> tuple:
    return (
        campaign_id,
        pos.leg_index,
        pos.rung,
        pos.notional_usd,
        pos.entry_time.isoformat(),
        pos.entry_price,
        pos.size,
        int(pos.closed),
        pos.exit_time.isoformat() if pos.exit_time else None,
        pos.exit_price,
        pos.exit_reason,
        pos.leg_kind,
        pos.broker_position_id,
        pos.broker_order_id,
        1 if pos.broker_unresolved else 0,
        pos.place_request_id,
        1 if pos.place_pending else 0,
    )


def insert_buy_the_dip_alert(
    store: TradingStore,
    *,
    created_at: str,
    event: str,
    payload_json: str,
) -> None:
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        connection.execute(
            """
            INSERT INTO buy_the_dip_alerts (created_at, event, payload_json)
            VALUES (?, ?, ?)
            """,
            (created_at, event, payload_json),
        )


def upsert_leg_position(
    store: TradingStore,
    campaign_id: str,
    position: CampaignPosition,
) -> None:
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        connection.execute(
            _UPSERT_POSITION_SQL,
            _position_values(campaign_id, position),
        )
        connection.commit()


def leg_blocks_new_placement(
    store: TradingStore, campaign_id: str, leg_index: int
) -> bool:
    """True when this leg row already has an in-flight or completed broker placement."""
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        row = connection.execute(
            """
            SELECT broker_position_id, broker_order_id, broker_unresolved,
                   place_pending, place_request_id
            FROM buy_the_dip_positions
            WHERE campaign_id = ? AND leg_index = ?
            """,
            (campaign_id, leg_index),
        ).fetchone()
    if row is None:
        return False
    if row["broker_position_id"] is not None:
        return True
    if row["broker_order_id"] is not None:
        return True
    if bool(row["broker_unresolved"]):
        return True
    if row["place_request_id"] is not None:
        return True
    if bool(row["place_pending"]) and row["broker_order_id"] is not None:
        return True
    return False


def list_live_campaign_ids(
    store: TradingStore,
    *,
    account: str | None = None,
) -> tuple[str, ...]:
    ensure_buy_the_dip_schema(store)
    sql = """
            SELECT campaign_id FROM buy_the_dip_campaigns
            WHERE live_mode = 1
            """
    params: list[object] = []
    if account is not None:
        sql += f" AND {_campaign_account_sql()} = ?"
        params.append(normalize_campaign_account(account))
    sql += " ORDER BY t0"
    with store._connect() as connection:
        rows = connection.execute(sql, params).fetchall()
    return tuple(str(row["campaign_id"]) for row in rows)


def list_live_campaigns_still_adding(
    store: TradingStore,
    symbol: str | None = None,
    *,
    account: str | None = None,
) -> tuple[CampaignState, ...]:
    ensure_buy_the_dip_schema(store)
    sql = """
            SELECT campaign_id FROM buy_the_dip_campaigns
            WHERE live_mode = 1 AND entry_enabled = 1
            """
    params: list[object] = []
    if symbol is not None:
        sql += " AND symbol = ?"
        params.append(symbol)
    if account is not None:
        sql += f" AND {_campaign_account_sql()} = ?"
        params.append(normalize_campaign_account(account))
    sql += " ORDER BY t0"
    with store._connect() as connection:
        rows = connection.execute(sql, params).fetchall()
    loaded: list[CampaignState] = []
    for row in rows:
        state = load_campaign(store, str(row["campaign_id"]))
        if state is not None:
            loaded.append(state)
    return tuple(loaded)


def total_open_live_long_notional_usd(
    store: TradingStore,
    *,
    account: str | None = None,
) -> float:
    ensure_buy_the_dip_schema(store)
    sql = """
            SELECT COALESCE(SUM(p.notional_usd), 0) AS total
            FROM buy_the_dip_positions p
            JOIN buy_the_dip_campaigns c ON c.campaign_id = p.campaign_id
            WHERE c.live_mode = 1 AND p.closed = 0
              AND p.broker_position_id IS NOT NULL
            """
    params: list[object] = []
    if account is not None:
        sql += f" AND {_campaign_account_sql('c.account')} = ?"
        params.append(normalize_campaign_account(account))
    with store._connect() as connection:
        row = connection.execute(sql, params).fetchone()
    return float(row["total"]) if row is not None else 0.0


def all_live_linked_broker_position_ids(
    store: TradingStore,
    *,
    account: str | None = None,
) -> frozenset[int]:
    ensure_buy_the_dip_schema(store)
    sql = """
            SELECT p.broker_position_id
            FROM buy_the_dip_positions p
            JOIN buy_the_dip_campaigns c ON c.campaign_id = p.campaign_id
            WHERE c.live_mode = 1 AND p.closed = 0
              AND p.broker_position_id IS NOT NULL
            """
    params: list[object] = []
    if account is not None:
        sql += f" AND {_campaign_account_sql('c.account')} = ?"
        params.append(normalize_campaign_account(account))
    with store._connect() as connection:
        rows = connection.execute(sql, params).fetchall()
    return frozenset(int(r["broker_position_id"]) for r in rows)


def book_has_unresolved_placement_rows(
    store: TradingStore,
    *,
    account: str | None = None,
) -> bool:
    ensure_buy_the_dip_schema(store)
    sql = """
            SELECT 1
            FROM buy_the_dip_positions p
            JOIN buy_the_dip_campaigns c ON c.campaign_id = p.campaign_id
            WHERE c.live_mode = 1 AND (
                (p.place_pending = 1 AND p.broker_position_id IS NULL)
                OR p.broker_unresolved = 1
            )
            """
    params: list[object] = []
    if account is not None:
        sql += f" AND {_campaign_account_sql('c.account')} = ?"
        params.append(normalize_campaign_account(account))
    sql += " LIMIT 1"
    with store._connect() as connection:
        row = connection.execute(sql, params).fetchone()
    return row is not None


def campaign_has_unresolved_placement_rows(
    store: TradingStore, campaign_id: str
) -> bool:
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        row = connection.execute(
            """
            SELECT 1 FROM buy_the_dip_positions
            WHERE campaign_id = ? AND (
                (place_pending = 1 AND broker_position_id IS NULL)
                OR broker_unresolved = 1
            )
            LIMIT 1
            """,
            (campaign_id,),
        ).fetchone()
    return row is not None


def persist_leg_and_campaign_atomic(
    store: TradingStore,
    state: CampaignState,
    position: CampaignPosition,
    *,
    phrase: str = "live",
) -> None:
    _ = phrase
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        connection.execute("BEGIN")
        connection.execute(
            _UPSERT_POSITION_SQL,
            _position_values(state.campaign_id, position),
        )
        connection.execute(
            """
            INSERT INTO buy_the_dip_campaigns (
                campaign_id, symbol, instrument_id, p0, t0, entry_enabled,
                halt_reason, halt_time, tp_level, tp_source, entry_expires_at,
                start_amount_usd, state_json, live_mode, account
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(campaign_id) DO UPDATE SET
                entry_enabled=excluded.entry_enabled,
                halt_reason=excluded.halt_reason,
                halt_time=excluded.halt_time,
                state_json=excluded.state_json,
                live_mode=excluded.live_mode,
                account=excluded.account
            """,
            _campaign_bind_values(state),
        )
        connection.execute("COMMIT")


def _delete_campaign_legs_in_connection(
    connection: sqlite3.Connection,
    campaign_id: str,
    leg_indices: tuple[int, ...],
) -> None:
    for leg_index in leg_indices:
        connection.execute(
            "DELETE FROM buy_the_dip_positions WHERE campaign_id = ? AND leg_index = ?",
            (campaign_id, leg_index),
        )


def upsert_campaign_with_leg_removals(
    store: TradingStore,
    state: CampaignState,
    removed_leg_indices: tuple[int, ...] = (),
) -> None:
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        connection.execute("BEGIN")
        connection.execute(
            """
        INSERT INTO buy_the_dip_campaigns (
            campaign_id, symbol, instrument_id, p0, t0, entry_enabled,
            halt_reason, halt_time, tp_level, tp_source, entry_expires_at,
            start_amount_usd, state_json, live_mode, account
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(campaign_id) DO UPDATE SET
            entry_enabled=excluded.entry_enabled,
            halt_reason=excluded.halt_reason,
            halt_time=excluded.halt_time,
            state_json=excluded.state_json,
            live_mode=excluded.live_mode,
            account=excluded.account
        """,
            _campaign_bind_values(state),
        )
        for pos in state.positions:
            connection.execute(
                _UPSERT_POSITION_SQL,
                _position_values(state.campaign_id, pos),
            )
        _delete_campaign_legs_in_connection(
            connection, state.campaign_id, removed_leg_indices
        )
        connection.execute("COMMIT")


def apply_live_start_transaction(
    store: TradingStore,
    *,
    new_state: CampaignState,
    superseded: tuple[CampaignState, ...],
    superseded_removed_legs: dict[str, tuple[int, ...]] | None = None,
    phrase: str = "live",
) -> None:
    _ = phrase
    removed_by_campaign = superseded_removed_legs or {}
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        connection.execute("BEGIN")
        for prior in superseded:
            connection.execute(
                """
                INSERT INTO buy_the_dip_campaigns (
                    campaign_id, symbol, instrument_id, p0, t0, entry_enabled,
                    halt_reason, halt_time, tp_level, tp_source, entry_expires_at,
                    start_amount_usd, state_json, live_mode, account
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(campaign_id) DO UPDATE SET
                    entry_enabled=excluded.entry_enabled,
                    halt_reason=excluded.halt_reason,
                    halt_time=excluded.halt_time,
                    state_json=excluded.state_json,
                    live_mode=excluded.live_mode,
                    account=excluded.account
                """,
                _campaign_bind_values(prior),
            )
            for pos in prior.positions:
                connection.execute(
                    _UPSERT_POSITION_SQL,
                    _position_values(prior.campaign_id, pos),
                )
            _delete_campaign_legs_in_connection(
                connection,
                prior.campaign_id,
                removed_by_campaign.get(prior.campaign_id, ()),
            )
        connection.execute(
            """
            INSERT INTO buy_the_dip_campaigns (
                campaign_id, symbol, instrument_id, p0, t0, entry_enabled,
                halt_reason, halt_time, tp_level, tp_source, entry_expires_at,
                start_amount_usd, state_json, live_mode, account
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(campaign_id) DO UPDATE SET
                entry_enabled=excluded.entry_enabled,
                halt_reason=excluded.halt_reason,
                halt_time=excluded.halt_time,
                state_json=excluded.state_json,
                live_mode=excluded.live_mode,
                account=excluded.account
            """,
            _campaign_bind_values(new_state),
        )
        for pos in new_state.positions:
            connection.execute(
                _UPSERT_POSITION_SQL,
                _position_values(new_state.campaign_id, pos),
            )
        connection.execute("COMMIT")


def delete_live_campaign(store: TradingStore, campaign_id: str) -> None:
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        connection.execute("BEGIN")
        connection.execute(
            "DELETE FROM buy_the_dip_positions WHERE campaign_id = ?",
            (campaign_id,),
        )
        connection.execute(
            "DELETE FROM buy_the_dip_campaigns WHERE campaign_id = ?",
            (campaign_id,),
        )
        connection.execute("COMMIT")


def _campaign_bind_values(state: CampaignState) -> tuple:
    return (
        state.campaign_id,
        state.symbol,
        state.instrument_id,
        state.p0,
        state.t0.isoformat(),
        int(state.entry_enabled),
        state.halt_reason,
        state.halt_time.isoformat() if state.halt_time else None,
        state.tp_level,
        state.tp_source,
        state.entry_expires_at.isoformat(),
        state.start_amount_usd,
        json.dumps(_campaign_meta(state)),
        1 if state.live_mode else 0,
        normalize_campaign_account(state.account),
    )


def upsert_campaign(store: TradingStore, state: CampaignState) -> None:
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        connection.execute(
            """
        INSERT INTO buy_the_dip_campaigns (
            campaign_id, symbol, instrument_id, p0, t0, entry_enabled,
            halt_reason, halt_time, tp_level, tp_source, entry_expires_at,
            start_amount_usd, state_json, live_mode, account
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(campaign_id) DO UPDATE SET
            entry_enabled=excluded.entry_enabled,
            halt_reason=excluded.halt_reason,
            halt_time=excluded.halt_time,
            state_json=excluded.state_json,
            live_mode=excluded.live_mode,
            account=excluded.account
        """,
            _campaign_bind_values(state),
        )
        for pos in state.positions:
            connection.execute(
                _UPSERT_POSITION_SQL,
                _position_values(state.campaign_id, pos),
            )
        connection.commit()


def load_campaign(store: TradingStore, campaign_id: str) -> CampaignState | None:
    ensure_buy_the_dip_schema(store)
    with store._connect() as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM buy_the_dip_campaigns WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()
        if row is None:
            return None
        meta = json.loads(row["state_json"])
        state = CampaignState(
            campaign_id=row["campaign_id"],
            symbol=row["symbol"],
            instrument_id=row["instrument_id"],
            p0=row["p0"],
            t0=datetime.fromisoformat(row["t0"]),
            entry_enabled=bool(row["entry_enabled"]),
            halt_reason=row["halt_reason"],
            halt_time=(
                datetime.fromisoformat(row["halt_time"]) if row["halt_time"] else None
            ),
            tp_level=row["tp_level"],
            tp_source=row["tp_source"],
            entry_expires_at=datetime.fromisoformat(row["entry_expires_at"]),
            start_amount_usd=row["start_amount_usd"],
            live_mode=bool(row["live_mode"]) if "live_mode" in row.keys() else False,
            account=normalize_campaign_account(
                row["account"] if "account" in row.keys() else None
            ),
        )
        _load_meta(meta, state)
        pos_rows = connection.execute(
            "SELECT * FROM buy_the_dip_positions WHERE campaign_id = ? ORDER BY leg_index",
            (campaign_id,),
        ).fetchall()
        for pr in pos_rows:
            state.positions.append(
                CampaignPosition(
                    rung=pr["rung"],
                    leg_index=pr["leg_index"],
                    notional_usd=pr["notional_usd"],
                    entry_time=datetime.fromisoformat(pr["entry_time"]),
                    entry_price=pr["entry_price"],
                    size=pr["size"],
                    closed=bool(pr["closed"]),
                    exit_time=(
                        datetime.fromisoformat(pr["exit_time"])
                        if pr["exit_time"]
                        else None
                    ),
                    exit_price=pr["exit_price"],
                    exit_reason=pr["exit_reason"],
                    leg_kind=pr["leg_kind"] or "down",
                    broker_position_id=(
                        int(pr["broker_position_id"])
                        if pr["broker_position_id"] is not None
                        else None
                    ),
                    broker_order_id=(
                        int(pr["broker_order_id"])
                        if pr["broker_order_id"] is not None
                        else None
                    ),
                    broker_unresolved=bool(pr["broker_unresolved"])
                    if "broker_unresolved" in pr.keys()
                    else False,
                    place_request_id=pr["place_request_id"]
                    if "place_request_id" in pr.keys()
                    else None,
                    place_pending=bool(pr["place_pending"])
                    if "place_pending" in pr.keys()
                    else False,
                )
            )
        state.next_leg_index = (
            max((p.leg_index for p in state.positions), default=0) + 1
        )
        return state
