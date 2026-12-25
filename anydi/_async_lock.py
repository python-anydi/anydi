import asyncio
from types import TracebackType
from typing import Any, Self

import anyio
from anyio.lowlevel import checkpoint_if_cancelled

try:
    from sniffio import current_async_library
except ImportError:  # pragma: no cover
    # Without sniffio AnyIO only supports asyncio.
    def current_async_library() -> str:
        return "asyncio"


class AsyncRLock:
    def __init__(self) -> None:
        self._lock: asyncio.Lock | anyio.Lock | None = None
        self._owner: asyncio.Task[Any] | anyio.TaskInfo | None = None
        self._count = 0

    async def acquire(self) -> None:
        # Bind on first use so the lock can be constructed outside an event loop.
        if self._lock is None:
            if current_async_library() == "asyncio":
                self._lock = asyncio.Lock()
            else:
                self._lock = anyio.Lock()

        if isinstance(self._lock, asyncio.Lock):
            task = asyncio.current_task()
            if task is None:
                raise RuntimeError("Lock acquisition requires a running task")
            if self._owner is task:
                self._count += 1
                return

            # asyncio.Lock takes an uncontended lock without yielding. Honour
            # pending Task.cancel() and AnyIO cancel scopes before taking it.
            if task.cancelling():
                await asyncio.sleep(0)
            await checkpoint_if_cancelled()
        else:
            task = anyio.get_current_task()
            if self._owner == task:
                self._count += 1
                return

        await self._lock.acquire()
        self._owner = task
        self._count = 1

    def release(self) -> None:
        if self._lock is None or self._owner is None:
            raise RuntimeError("Lock can only be released by the owner")
        task = (
            asyncio.current_task()
            if isinstance(self._lock, asyncio.Lock)
            else anyio.get_current_task()
        )
        if self._owner != task:
            raise RuntimeError("Lock can only be released by the owner")
        self._count -= 1
        if self._count == 0:
            self._owner = None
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
