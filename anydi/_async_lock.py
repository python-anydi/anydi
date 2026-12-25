import asyncio
from collections.abc import Awaitable, Callable
from functools import cache
from types import TracebackType
from typing import Any, Self

import anyio
from anyio.lowlevel import checkpoint_if_cancelled, current_token

try:
    import sniffio
except ImportError:
    sniffio = None

_thread_local = getattr(sniffio, "thread_local", None)


def _using_asyncio() -> bool:
    if sniffio is None:
        return True
    if _thread_local is None:
        return sniffio.current_async_library() == "asyncio"
    name = _thread_local.name or sniffio.current_async_library_cvar.get()
    return name is None or name == "asyncio"


@cache
def _asyncio_checkpoint() -> Callable[[], Awaitable[None]]:
    backend = getattr(current_token(), "backend_class", None)
    return getattr(backend, "checkpoint_if_cancelled", checkpoint_if_cancelled)


class AsyncRLock:
    def __init__(self) -> None:
        self._lock: asyncio.Lock | anyio.Lock | None = None
        self._owner: asyncio.Task[Any] | anyio.TaskInfo | None = None
        self._count = 0
        self._asyncio: bool | None = None

    async def acquire(self) -> None:
        if self._asyncio is None:
            self._asyncio = _using_asyncio()
            if not self._asyncio:
                self._lock = anyio.Lock()

        if self._asyncio:
            task = asyncio.current_task()
            if task is None:
                raise RuntimeError("Lock acquisition requires a running task")
            if self._owner is task:
                self._count += 1
                return

            if task.cancelling():
                await asyncio.sleep(0)
            checkpoint = _asyncio_checkpoint()
            await checkpoint()
            if self._owner is not None and self._lock is None:
                await self._reserve_for_owner()
        else:
            task = anyio.get_current_task()
            if self._owner == task:
                self._count += 1
                return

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
