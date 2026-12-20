"""Mockable websocket transport for the quote stream."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol


class WebSocketTransport(Protocol):
    def connect(self, endpoint: str) -> None: ...
    def send_json(self, payload: dict[str, Any]) -> None: ...
    def receive(self) -> bytes | str | None: ...
    def close(self) -> None: ...


@dataclass
class MockWebSocketTransport:
    """In-memory transport for tests and offline replay."""

    sent: list[dict[str, Any]] = field(default_factory=list)
    inbox: list[bytes | str] = field(default_factory=list)
    connected: bool = False
    endpoint: str | None = None
    on_send: Callable[[dict[str, Any]], None] | None = None

    def connect(self, endpoint: str) -> None:
        self.endpoint = endpoint
        self.connected = True

    def send_json(self, payload: dict[str, Any]) -> None:
        if not self.connected:
            raise RuntimeError("mock websocket not connected")
        self.sent.append(payload)
        if self.on_send is not None:
            self.on_send(payload)

    def receive(self) -> bytes | str | None:
        if not self.inbox:
            return None
        return self.inbox.pop(0)

    def close(self) -> None:
        self.connected = False

    def push_frames(self, frames: Iterable[bytes | str]) -> None:
        self.inbox.extend(frames)


@dataclass
class ReconnectPolicy:
    initial_backoff_seconds: float = 1.0
    max_backoff_seconds: float = 30.0
    attempt: int = 0

    def next_sleep(self) -> float:
        self.attempt += 1
        backoff = min(
            self.max_backoff_seconds,
            self.initial_backoff_seconds * (2 ** (self.attempt - 1)),
        )
        return backoff

    def reset(self) -> None:
        self.attempt = 0


class QuoteStreamSession:
    """Drives subscribe/resubscribe over a transport with reconnect bookkeeping."""

    def __init__(
        self,
        transport: WebSocketTransport,
        *,
        endpoint: str,
        reconnect: ReconnectPolicy | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._transport = transport
        self._endpoint = endpoint
        self._subscribed: set[int] = set()
        self._reconnect = reconnect or ReconnectPolicy()
        self._sleep = sleep_fn
        self.reconnect_count = 0

    @property
    def subscribed(self) -> frozenset[int]:
        return frozenset(self._subscribed)

    def connect(self, *, resubscribe: bool = False) -> None:
        self._transport.connect(self._endpoint)
        if resubscribe and self._subscribed:
            self.resubscribe_all()

    def ensure_subscribed(self) -> None:
        """Open socket if needed and (re)send Subscribe for known instruments."""
        if not self._transport.connected:
            self.connect(resubscribe=True)
            return
        if self._subscribed:
            self.resubscribe_all()

    def mark_session_stable(self) -> None:
        """Reset reconnect backoff after auth ack or first parsed rate."""
        self._reconnect.reset()

    def close(self) -> None:
        self._transport.close()

    def apply_symbol_diff(
        self, added: Iterable[int], removed: Iterable[int], *, snapshot: bool = True
    ) -> None:
        from muse_bot.quote_stream.ws_messages import (
            subscribe_message,
            unsubscribe_message,
        )

        removed_list = list(removed)
        added_list = list(added)
        if removed_list:
            self._transport.send_json(unsubscribe_message(removed_list))
            self._subscribed.difference_update(removed_list)
        if added_list:
            self._transport.send_json(subscribe_message(added_list, snapshot=snapshot))
            self._subscribed.update(added_list)

    def resubscribe_all(self) -> None:
        if not self._subscribed:
            return
        from muse_bot.quote_stream.ws_messages import subscribe_message

        self._transport.send_json(
            subscribe_message(sorted(self._subscribed), snapshot=True)
        )

    def reconnect(self) -> None:
        self.reconnect_count += 1
        try:
            self._transport.close()
        except Exception:
            pass
        delay = self._reconnect.next_sleep()
        self._sleep(delay)
        self.connect(resubscribe=True)

    def iter_messages(self) -> Iterator[dict[str, Any]]:
        from muse_bot.quote_stream.ws_messages import parse_ws_frame

        while True:
            frame = self._transport.receive()
            if frame is None:
                return
            for message in parse_ws_frame(frame):
                yield message


def send_json(transport: WebSocketTransport, payload: dict[str, Any]) -> str:
    transport.send_json(payload)
    return json.dumps(payload, sort_keys=True)
