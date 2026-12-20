"""Minimal SQLite store for Buy the Dip (stream quotes + campaign tables)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEFAULT_DB_PATH = Path(".muse-bot/muse-bot.sqlite")

_INTERVAL_DURATIONS = {
    "OneMinute": timedelta(minutes=1),
}


@dataclass(frozen=True)
class StoredRate:
    instrument_id: int
    timestamp: str
    bid: float
    ask: float
    last_execution: float | None = None


@dataclass(frozen=True)
class StoredCandle:
    instrument_id: int
    interval: str
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


def parse_api_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def candle_interval_duration(interval: str) -> timedelta:
    try:
        return _INTERVAL_DURATIONS[interval]
    except KeyError as exc:
        raise ValueError(f"unsupported candle interval {interval!r}") from exc


class TradingStore:
    """SQLite access for streamed quotes and Buy the Dip persistence."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path or DEFAULT_DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_base_schema()

    def _ensure_base_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS stream_rate_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    instrument_id INTEGER NOT NULL,
                    rate_timestamp TEXT NOT NULL,
                    bid REAL NOT NULL,
                    ask REAL NOT NULL,
                    price_rate_id TEXT,
                    fetched_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_stream_rates_instrument_ts
                ON stream_rate_snapshots (instrument_id, rate_timestamp DESC)
                """
            )
            connection.commit()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30.0)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()

    def insert_stream_rate(
        self,
        rate: StoredRate,
        *,
        fetched_at: str,
        price_rate_id: str | None = None,
    ) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO stream_rate_snapshots (
                    instrument_id, rate_timestamp, bid, ask, price_rate_id, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    rate.instrument_id,
                    rate.timestamp,
                    rate.bid,
                    rate.ask,
                    price_rate_id,
                    fetched_at,
                ),
            )
            connection.commit()
            return int(cursor.lastrowid)

    def get_latest_stream_rate(self, instrument_id: int) -> StoredRate | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT instrument_id, rate_timestamp, bid, ask
                FROM stream_rate_snapshots
                WHERE instrument_id = ?
                ORDER BY rate_timestamp DESC, id DESC
                LIMIT 1
                """,
                (instrument_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredRate(
            instrument_id=row["instrument_id"],
            timestamp=row["rate_timestamp"],
            bid=row["bid"],
            ask=row["ask"],
        )

    def get_latest_rate(self, instrument_id: int) -> StoredRate | None:
        """Alias for streamed quotes (no REST snapshot table in muse-bot)."""
        return self.get_latest_stream_rate(instrument_id)

    def median_rate_spread_width(self, instrument_id: int) -> float | None:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT bid, ask FROM stream_rate_snapshots
                WHERE instrument_id = ?
                ORDER BY id DESC
                LIMIT 50
                """,
                (instrument_id,),
            ).fetchall()
        if not rows:
            return None
        spreads = sorted(float(r["ask"]) - float(r["bid"]) for r in rows)
        mid = len(spreads) // 2
        if len(spreads) % 2:
            return spreads[mid]
        return (spreads[mid - 1] + spreads[mid]) / 2.0

    def get_recent_candles(
        self,
        *,
        instrument_id: int,
        interval: str,
        limit: int = 10,
    ) -> tuple[StoredCandle, ...]:
        _ = instrument_id, interval, limit
        return ()