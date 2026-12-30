import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import nullcontext

import anyio
import pytest

from anydi import Container


def test_failed_start_only_closes_new_resources() -> None:
    container = Container()
    events: list[str] = []
    fail = True

    @container.provider(scope="singleton")
    def existing() -> Iterator[int]:
        try:
            yield 1
        finally:
            events.append("existing")

    @container.provider(scope="singleton")
    def connection() -> Iterator[str]:
        try:
            yield "open"
        finally:
            events.append("connection")

    class Service:
        def __init__(self, conn: str) -> None:
            self.conn = conn

    container.register(Service)

    @container.provider(scope="singleton")
    def client(service: Service) -> Iterator[bytes]:
        if fail:
            raise ValueError("startup failed")
        yield service.conn.encode()

    container.resolve(int)
    with pytest.raises(ValueError, match="startup failed"):
        with container:
            raise AssertionError("startup should fail")

    assert events == ["connection"]
    assert container.is_resolved(int)
    assert not container.is_resolved(str)
    assert not container.is_resolved(Service)

    fail = False
    with container:
        assert container.resolve(bytes) == b"open"
    assert events == ["connection", "connection", "existing"]


async def test_cancelled_start_closes_new_resources() -> None:
    container = Container()
    events: list[str] = []
    starting = asyncio.Event()

    @container.provider(scope="singleton")
    async def connection() -> AsyncIterator[str]:
        try:
            yield "open"
        finally:
            await asyncio.sleep(0)
            events.append("connection")

    @container.provider(scope="singleton")
    async def client(conn: str) -> AsyncIterator[bytes]:
        starting.set()
        await asyncio.Event().wait()
        yield conn.encode()

    task = asyncio.create_task(container.astart())
    await asyncio.wait_for(starting.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not container.is_resolved(str)
    assert events == ["connection"]
    await container.aclose()
    assert events == ["connection"]


@pytest.mark.parametrize("fail", [False, True])
async def test_mixed_resources_close_in_reverse_order(fail: bool) -> None:
    container = Container()
    events: list[str] = []

    @container.provider(scope="singleton")
    def connection() -> Iterator[str]:
        try:
            yield "open"
        finally:
            events.append("connection")

    @container.provider(scope="singleton")
    async def client(conn: str) -> AsyncIterator[bytes]:
        try:
            yield conn.encode()
        finally:
            events.append("client")

    @container.provider(scope="singleton")
    def session(data: bytes) -> Iterator[int]:
        try:
            yield len(data)
        finally:
            events.append("session")
            if fail:
                raise RuntimeError("session failed")

    with pytest.raises(RuntimeError, match="session failed") if fail else nullcontext():
        async with container:
            assert await container.aresolve(int) == 4

    assert events == ["session", "client", "connection"]
    assert not any(container.is_resolved(key) for key in (int, bytes, str))
    await container.aclose()
    assert events == ["session", "client", "connection"]


async def test_cancelled_scope_runs_sync_cleanup_and_async_task_group() -> None:
    container = Container()
    events: list[str] = []

    @container.provider(scope="request")
    def connection() -> Iterator[str]:
        try:
            yield "open"
        finally:
            events.append("connection")

    @container.provider(scope="request")
    async def client(conn: str) -> AsyncIterator[bytes]:
        async with anyio.create_task_group():
            try:
                yield conn.encode()
            finally:
                with anyio.CancelScope(shield=True):
                    await anyio.sleep(0)
                    events.append("client")

    with anyio.CancelScope() as scope:
        async with container.arequest_context():
            await container.aresolve(bytes)
            scope.cancel()
            await anyio.sleep(0)

    assert events == ["client", "connection"]


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_resource_enters_after_request_exit(asynchronous: bool) -> None:
    container = Container()
    started = asyncio.Event()
    resume = asyncio.Event()
    closed: list[str] = []
    loop = asyncio.get_running_loop()

    @container.provider(scope="request")
    def sync_resource() -> Iterator[str]:
        loop.call_soon_threadsafe(started.set)
        asyncio.run_coroutine_threadsafe(resume.wait(), loop).result(timeout=5)
        try:
            yield "sync"
        finally:
            closed.append("sync")

    @container.provider(scope="request")
    async def async_resource() -> AsyncIterator[bytes]:
        started.set()
        await resume.wait()
        try:
            yield b"async"
        finally:
            await asyncio.sleep(0)
            closed.append("async")

    async with container.arequest_context():
        task = asyncio.create_task(container.aresolve(bytes if asynchronous else str))
        await asyncio.wait_for(started.wait(), timeout=5)

    resume.set()
    with pytest.raises(LookupError, match="closed"):
        await asyncio.wait_for(task, timeout=5)
    assert closed == ["async" if asynchronous else "sync"]


async def test_resource_cannot_join_a_stack_already_being_closed() -> None:
    container = Container()
    closing = asyncio.Event()
    finished = asyncio.Event()
    events: list[str] = []

    @container.provider(scope="request")
    async def first() -> AsyncIterator[str]:
        try:
            yield "first"
        finally:
            closing.set()
            await asyncio.wait_for(finished.wait(), timeout=5)
            events.append("first closed")

    @container.provider(scope="request")
    async def late() -> AsyncIterator[bytes]:
        events.append("late opened")
        try:
            yield b"late"
        finally:
            events.append("late closed")

    async def child() -> None:
        await closing.wait()
        try:
            with pytest.raises(LookupError, match="closed"):
                await container.aresolve(bytes)
        finally:
            finished.set()

    async with container.arequest_context():
        await container.aresolve(str)
        task = asyncio.create_task(child())
    await task
    assert events.count("late opened") == events.count("late closed")
    assert events[-1] == "first closed"
