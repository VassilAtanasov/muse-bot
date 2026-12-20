"""Process-wide inner lock for buy-the-dip live start and tick (per DB directory)."""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Shell loop ``buy-the-dip-loop.sh`` uses flock on this file; inner lock must differ.
SHELL_LOOP_OUTER_LOCK_PATH = Path("/workspace/live-tick/buy-the-dip-tick.lock")
SHELL_LOOP_OUTER_LOCK_BASENAME = "buy-the-dip-tick.lock"
INNER_LOCK_FILENAME = "buy-the-dip-tick-inner.lock"


def validate_inner_buy_the_dip_tick_lock_path(lock_path: Path) -> None:
    resolved = lock_path.resolve()
    if resolved.name == SHELL_LOOP_OUTER_LOCK_BASENAME:
        raise ValueError(
            f"buy-the-dip inner lock must not use {SHELL_LOOP_OUTER_LOCK_BASENAME!r} "
            f"(reserved for shell loop flock at {SHELL_LOOP_OUTER_LOCK_PATH})"
        )
    try:
        if resolved == SHELL_LOOP_OUTER_LOCK_PATH.resolve():
            raise ValueError(
                "buy-the-dip inner lock must not equal the shell loop flock path "
                f"{SHELL_LOOP_OUTER_LOCK_PATH}"
            )
    except OSError:
        pass


class BuyTheDipTickLockError(RuntimeError):
    """Another process holds the buy-the-dip live tick lock."""


def buy_the_dip_tick_lock_path_for_db(db_path: Path | str) -> Path:
    parent = Path(db_path).resolve().parent
    lock_path = parent / INNER_LOCK_FILENAME
    validate_inner_buy_the_dip_tick_lock_path(lock_path)
    return lock_path


@contextmanager
def buy_the_dip_tick_lock(
    lock_path: Path,
    *,
    blocking: bool = True,
) -> Iterator[None]:
    validate_inner_buy_the_dip_tick_lock_path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if blocking:
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BuyTheDipTickLockError(
                    "buy-the-dip tick lock is held; retry after the current start/tick"
                ) from exc
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
