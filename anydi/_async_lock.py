from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from functools import cache
from types import TracebackType
from typing import Any, Self

import anyio
from anyio.lowlevel import checkpoint_if_cancelled, current_token


@cache
def _asyncio_checkpoint() -> Callable[[], Awaitable[None]]:
    backend = getattr(current_token(), "backend_class", None)
    return getattr(backend, "checkpoint_if_cancelled", checkpoint_if_cancelled)


async def acquire_thread_lock(lock: threading.RLock) -> None:
    """Let the event loop run while another thread finishes a cache miss."""
    if lock.acquire(False):
        return
    # Cancellation must not leave a worker acquiring the lock on our behalf.
    # Back off only on actual contention between threads.
    delay = 0.0001
    while True:
        await anyio.sleep(delay)
        if lock.acquire(False):
            return
        delay = min(delay * 2, 0.005)


async def checkpoint() -> None:
    """Observe cancellation before starting a synchronous factory."""
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    if task is None:
        await checkpoint_if_cancelled()
        return
    if task.cancelling():
        await asyncio.sleep(0)
    await _asyncio_checkpoint()()


class AsyncRLock:
    __slots__ = ("_asyncio", "_count", "_lock", "_owner")

    def __init__(self) -> None:
        self._lock: asyncio.Lock | anyio.Lock | None = None
        self._owner: asyncio.Task[Any] | anyio.TaskInfo | None = None
        self._count = 0
        self._asyncio = True

    async def acquire(self) -> None:
        try:
            task: asyncio.Task[Any] | anyio.TaskInfo | None = asyncio.current_task()
        except RuntimeError:
            task = None
        if task is None:
            if self._lock is None:
                self._asyncio = False
                self._lock = anyio.Lock()
            task = anyio.get_current_task()
            if self._owner == task:
                self._count += 1
                return
        else:
            if self._owner is task:
                self._count += 1
                return

            if task.cancelling():
                await asyncio.sleep(0)
            checkpoint = _asyncio_checkpoint()
            await checkpoint()
            if self._owner is not None and self._lock is None:
                await self._reserve_for_owner()

        if self._lock is not None:
            await self._lock.acquire()
        self._owner = task
        self._count = 1

    async def _reserve_for_owner(self) -> None:
        lock = asyncio.Lock()
        await lock.acquire()
        self._lock = lock

    def release(self) -> None:
        if self._owner is None:
            raise RuntimeError("Lock can only be released by the owner")
        task = asyncio.current_task() if self._asyncio else anyio.get_current_task()
        if self._owner != task:
            raise RuntimeError("Lock can only be released by the owner")
        self._release_owned()

    def _release_owned(self) -> None:
        """Release from the same resolver frame that acquired this lock."""
        self._count -= 1
        if self._count == 0:
            self._owner = None
            if self._lock is not None:
                self._lock.release()

    async def __aenter__(self) -> Self:
        await self.acquire()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> Any:
        self.release()
