"""Poll broker order lookup until resolved, rejected, or deadline (Buy the Dip)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from muse_bot.etoro import (
    EtoroApiError,
    EtoroClient,
    OrderLookupFill,
    broker_error_from_lookup,
    fill_from_order_lookup,
    order_lookup_state_rejected,
    position_ids_from_order_lookup,
)

SubmittedOrderOutcome = Literal["resolved", "unresolved", "rejected", "ambiguous"]


@dataclass(frozen=True)
class LiveOrderResolveTiming:
    resolution_deadline_seconds: float = 12.0
    order_lookup_delay_seconds: float = 0.45
    order_lookup_timeout_seconds: float = 2.0


@dataclass(frozen=True)
class SubmittedOrderResolution:
    outcome: SubmittedOrderOutcome
    position_id: int | None = None
    lookup_status: str | None = None
    broker_error: str | None = None


def poll_submitted_order_resolution(
    client: EtoroClient,
    *,
    order_id: int,
    instrument_id: int | None,
    is_buy: bool,
    timing: LiveOrderResolveTiming,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> SubmittedOrderResolution:
    deadline_at = monotonic() + timing.resolution_deadline_seconds
    lookup_status: str | None = None
    broker_error: str | None = None
    skip_order_lookup = False

    def deadline_exceeded() -> bool:
        return monotonic() >= deadline_at

    while not deadline_exceeded():
        if not skip_order_lookup and not deadline_exceeded():
            try:
                lookup_response = client.lookup_order(
                    order_id,
                    timeout=timing.order_lookup_timeout_seconds,
                )
            except EtoroApiError as exc:
                if "404" in str(exc).lower() or "not found" in str(exc).lower():
                    skip_order_lookup = True
            else:
                fill = fill_from_order_lookup(lookup_response)
                lookup_status = fill.state
                if order_lookup_state_rejected(fill.state):
                    broker_error = broker_error_from_lookup(lookup_response)
                    return SubmittedOrderResolution(
                        outcome="rejected",
                        lookup_status=lookup_status,
                        broker_error=broker_error,
                    )
                position_ids = position_ids_from_order_lookup(lookup_response)
                if len(position_ids) > 1:
                    return SubmittedOrderResolution(
                        outcome="ambiguous",
                        lookup_status=lookup_status,
                    )
                resolved = _position_id_from_fill_or_portfolio(
                    client, fill, order_id, instrument_id, is_buy
                )
                if resolved is not None:
                    return SubmittedOrderResolution(
                        outcome="resolved",
                        position_id=resolved,
                        lookup_status=lookup_status,
                    )

        if deadline_exceeded():
            break
        resolved_id = client.find_open_position_id(
            order_id=order_id,
            instrument_id=instrument_id,
            is_buy=is_buy,
        )
        if resolved_id is not None:
            return SubmittedOrderResolution(
                outcome="resolved",
                position_id=resolved_id,
                lookup_status=lookup_status,
            )
        sleep(timing.order_lookup_delay_seconds)

    return SubmittedOrderResolution(
        outcome="unresolved",
        lookup_status=lookup_status,
        broker_error=broker_error,
    )


def _position_id_from_fill_or_portfolio(
    client: EtoroClient,
    fill: OrderLookupFill,
    order_id: int,
    instrument_id: int | None,
    is_buy: bool,
) -> int | None:
    if fill.position_id is not None:
        return fill.position_id
    return client.find_open_position_id(
        order_id=order_id,
        instrument_id=instrument_id,
        is_buy=is_buy,
    )