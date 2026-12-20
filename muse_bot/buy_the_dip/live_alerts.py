"""Operator alerts for buy-the-dip live events."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from muse_bot.storage import TradingStore

_logger = logging.getLogger(__name__)


def emit_buy_the_dip_alert(
    store: TradingStore | None,
    event: str,
    **fields: Any,
) -> None:
    payload = {"event": event, **fields}
    line = json.dumps(payload, sort_keys=True, default=str)
    _logger.warning("BUY_THE_DIP_ALERT %s", line)
    if store is not None:
        from muse_bot.buy_the_dip.persistence import insert_buy_the_dip_alert

        insert_buy_the_dip_alert(
            store,
            created_at=datetime.now(UTC).isoformat(),
            event=event,
            payload_json=line,
        )
