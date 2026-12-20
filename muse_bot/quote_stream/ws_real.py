"""Production eToro websocket transport (wss://ws.etoro.com/ws)."""

from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from muse_bot.etoro import BUY_THE_DIP_USER_KEY_ENV
from muse_bot.quote_stream.auth import _reject_retired_name
from muse_bot.quote_stream.ws_messages import authenticate_message


class EtoroWebSocketTransport:
    """Threaded ``websockets`` client with auth, queue and liveness tracking."""

    def __init__(
        self,
        *,
        receive_queue_size: int = 4096,
        environ: Mapping[str, str] | None = None,
        utility_user_key_env: str = BUY_THE_DIP_USER_KEY_ENV,
        authenticate: bool = True,
        idle_timeout_seconds: float = 120.0,
        on_reader_exit: Callable[[], None] | None = None,
        on_queue_drop: Callable[[], None] | None = None,
    ) -> None:
        self._queue: queue.Queue[bytes | str] = queue.Queue(maxsize=receive_queue_size)
        self._ws: Any = None
        self._endpoint: str | None = None
        self._socket_open = False
        self._reader_alive = False
        self._reader: threading.Thread | None = None
        self._stop = threading.Event()
        self._environ = dict(environ or {})
        self._utility_user_key_env = utility_user_key_env
        self._authenticate = authenticate
        self._idle_timeout_seconds = idle_timeout_seconds
        self._on_reader_exit = on_reader_exit
        self._on_queue_drop = on_queue_drop
        self._last_frame_mono = 0.0
        self.queue_drops = 0
        self.authenticated = False
        self.last_auth_sent = False

    @property
    def connected(self) -> bool:
        return self._socket_open and self._reader_alive

    @property
    def transport_live(self) -> bool:
        if not self.connected:
            return False
        if self._last_frame_mono <= 0:
            return True
        return (time.monotonic() - self._last_frame_mono) <= self._idle_timeout_seconds

    @property
    def idle_seconds(self) -> float | None:
        if self._last_frame_mono <= 0:
            return None
        return max(0.0, time.monotonic() - self._last_frame_mono)

    def connect(self, endpoint: str) -> None:
        if self._socket_open:
            return
        from websockets.sync.client import connect

        _reject_retired_name(self._utility_user_key_env)
        self.authenticated = False
        self._last_frame_mono = 0.0
        self.last_auth_sent = False
        if self._authenticate:
            user_key = self._environ.get(self._utility_user_key_env, "").strip()
            api_key = self._environ.get("ETORO_API_KEY", "").strip()
            if not user_key or not api_key:
                raise RuntimeError(
                    "websocket auth requires user key and ETORO_API_KEY in env"
                )
        self._endpoint = endpoint
        self._ws = connect(endpoint, open_timeout=30, close_timeout=5)
        self._socket_open = True
        self._stop.clear()
        if self._authenticate:
            user_key = self._environ.get(self._utility_user_key_env, "").strip()
            api_key = self._environ.get("ETORO_API_KEY", "").strip()
            self.send_json(authenticate_message(user_key=user_key, api_key=api_key))
            self.last_auth_sent = True
        self._reader_alive = True
        self._reader = threading.Thread(
            target=self._read_loop, name="etoro-ws-reader", daemon=True
        )
        self._reader.start()

    def close(self) -> None:
        self._socket_open = False
        self._reader_alive = False
        self._stop.set()
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None

    def send_json(self, payload: dict[str, Any]) -> None:
        if not self._socket_open or self._ws is None:
            raise RuntimeError("eToro websocket not connected")
        self._ws.send(json.dumps(payload))

    def receive(self) -> bytes | str | None:
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            return None

    def note_authenticated(self) -> None:
        self.authenticated = True

    def _read_loop(self) -> None:
        assert self._ws is not None
        try:
            while self._socket_open and not self._stop.is_set():
                try:
                    frame = self._ws.recv(timeout=1.0)
                except TimeoutError:
                    continue
                except Exception:
                    break
                if frame is None:
                    continue
                self._last_frame_mono = time.monotonic()
                try:
                    self._queue.put(frame, block=False)
                except queue.Full:
                    self.queue_drops += 1
                    if self._on_queue_drop is not None:
                        self._on_queue_drop()
        finally:
            self._reader_alive = False
            self._socket_open = False
            if self._on_reader_exit is not None:
                self._on_reader_exit()
