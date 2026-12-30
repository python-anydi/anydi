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
