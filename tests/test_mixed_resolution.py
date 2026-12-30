import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

import pytest

from anydi import Container


class Item: ...


class Holder:
    def __init__(self, item: Item) -> None:
        self.item = item


async def test_worker_sees_replaced_singleton_after_release_and_reset() -> None:
    c = Container()
    last = Item()
    values = iter([None, (), last])
    c.register(object, lambda: next(values), scope="singleton")
    c.build()

    with ThreadPoolExecutor(max_workers=1) as pool:

        def read() -> object:
            return pool.submit(c.resolve, object).result(timeout=5)

        assert read() is None
        assert read() is None
        assert await c.aresolve(object) is None
        c.release(object)
        second = await c.aresolve(object)
        assert second == ()
        assert read() is second
        c.reset()
        assert read() is last
        assert await c.aresolve(object) is last


@pytest.mark.parametrize("scope", ["singleton", "request", "custom"])
def test_threads_share_first_resource_and_close_once(scope: str) -> None:
    c = Container()
    c.register_scope("custom")
    opened: list[Item] = []
    closed: list[Item] = []
    start = threading.Barrier(6, timeout=5)

    @c.provider(scope=scope)
    def item() -> Iterator[Item]:
        value = Item()
        opened.append(value)
        try:
            yield value
        finally:
            closed.append(value)

    def worker() -> Item:
        start.wait()
        return c.resolve(Item)

    c.build()
    with c.scoped_context("custom" if scope == "custom" else "request"):
        with ThreadPoolExecutor(max_workers=start.parties) as pool:
            futures = [
                pool.submit(copy_context().run, worker) for _ in range(start.parties)
            ]
            values = [future.result(timeout=5) for future in futures]
        assert opened == [values[0]]
        assert all(value is values[0] for value in values)
        assert not closed
    c.close()
    assert closed == opened


@pytest.mark.parametrize("scope", ["singleton", "request", "custom"])
@pytest.mark.parametrize("nested", [False, True])
async def test_sync_first(scope: str, nested: bool) -> None:
    c = Container()
    c.register_scope("custom")
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    calls = []

    @c.provider(scope=scope)
    def item() -> Item:
        calls.append(1)
        if len(calls) == 1:
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5), "the async waiter blocked the event loop"
        return Item()

    c.register(Holder, scope=scope)
    c.build()
    async with (
        asyncio.timeout(5),
        c.ascoped_context("custom" if scope == "custom" else "request"),
    ):
        owner = asyncio.create_task(asyncio.to_thread(c.resolve, Item))
        try:
            await started.wait()
            # Run the async caller up to its first suspension before unblocking
            # the thread. A synchronous wait here would stall the loop.
            waiter = asyncio.create_task(c.aresolve(Holder if nested else Item))
            await asyncio.sleep(0)
        finally:
            release.set()
        first, second = await asyncio.gather(owner, waiter)
        assert (second.item if isinstance(second, Holder) else second) is first
        assert c.resolve(Item) is first
        assert len(calls) == 1


@pytest.mark.parametrize("scope", ["singleton", "request"])
async def test_async_first_resource(scope: str) -> None:
    c = Container()
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    calls = []
    closed = []

    @c.provider(scope=scope)
    def item() -> Iterator[Item]:
        obj = Item()
        calls.append(obj)
        if len(calls) == 1:
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
        yield obj
        closed.append(obj)

    c.build()
    async with asyncio.timeout(5), c.arequest_context():
        owner = asyncio.create_task(c.aresolve(Item))
        await started.wait()
        waiting = asyncio.Event()

        def resolve() -> Item:
            loop.call_soon_threadsafe(waiting.set)
            return c.resolve(Item)

        waiter = asyncio.create_task(asyncio.to_thread(resolve))
        try:
            await waiting.wait()
        finally:
            release.set()
        first, second = await asyncio.gather(owner, waiter)
        assert first is second
        assert calls == [first]
    await c.aclose()
    assert closed == [first]


async def test_cancelled_waiter_and_failed_owner_can_retry() -> None:
    c = Container()
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    attempts = 0

    @c.provider(scope="singleton")
    def item() -> Item:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            raise ValueError("first attempt")
        return Item()

    c.build()
    async with asyncio.timeout(5):
        owner = asyncio.create_task(asyncio.to_thread(c.resolve, Item))
        try:
            await started.wait()
            waiter = asyncio.create_task(c.aresolve(Item))
            retry = asyncio.create_task(c.aresolve(Item))
            await asyncio.sleep(0)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
        finally:
            release.set()
        with pytest.raises(ValueError, match="first attempt"):
            await owner
        assert await retry is c.resolve(Item)
        assert attempts == 2


async def test_mixed_graph_does_not_hold_thread_lock_across_await() -> None:
    c = Container()
    calls = []

    @c.provider(scope="request")
    def item() -> Item:
        obj = Item()
        calls.append(obj)
        return obj

    @c.provider(scope="request")
    async def lookup() -> int:
        await asyncio.to_thread(c.resolve, Item)
        return 42

    @c.provider(scope="request")
    def holder(number: int, value: Item) -> Holder:
        assert number == 42
        return Holder(value)

    @c.provider(scope="request")
    async def top(value: Holder) -> str:
        assert value.item is calls[0]
        return "ok"

    c.build()
    async with asyncio.timeout(5), c.arequest_context():
        assert await c.aresolve(str) == "ok"
        assert c.resolve(Holder).item is calls[0]
        assert len(calls) == 1


async def test_cancelled_resource_does_not_leave_a_reservation() -> None:
    c = Container()
    started = asyncio.Event()
    closed = []

    class Resource:
        async def __aenter__(self) -> "Resource":
            if not started.is_set():
                started.set()
                await asyncio.Event().wait()
            return self

        async def __aexit__(self, *args: object) -> None:
            closed.append(self)

    c.register(Resource)
    c.build()
    async with asyncio.timeout(5):
        owner = asyncio.create_task(c.aresolve(Resource))
        await started.wait()
        with pytest.raises(RuntimeError, match="aresolve"):
            c.resolve(Resource)
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
        resource = await c.aresolve(Resource)
        assert c.resolve(Resource) is resource
        await c.aclose()
        assert closed == [resource]
