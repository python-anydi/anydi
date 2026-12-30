import asyncio
import threading
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context, copy_context

import pytest

from anydi import Container


class Port: ...


class OtherPort: ...


class Repository(Port, OtherPort):
    def __init__(self, value: str = "original") -> None:
        self.value = value


class Service:
    def __init__(self, repo: Port) -> None:
        self.repo = repo


@pytest.fixture
def container() -> Container:
    c = Container()
    c.register(Repository, alias=[Port, OtherPort])
    c.register(Service)
    c.build()
    return c


def test_nested_overrides_restore_previous_binding(container: Container) -> None:
    with container.test_mode():
        service = container.resolve(Service)
        repo = container.resolve(Repository)
        outer, inner = Repository("outer"), Repository("inner")
        with container.override(Port, outer):
            assert service.repo is outer

            def fail_inner() -> None:
                with container.override(OtherPort, inner):
                    assert container.resolve(Port) is inner
                    assert service.repo is inner
                    raise ValueError("stop")

            with pytest.raises(ValueError, match="stop"):
                fail_inner()
            assert service.repo is outer
            assert container.create(OtherPort) is outer
        assert service.repo is repo


def test_nested_override_same_key(container: Container) -> None:
    first, second = Repository("first"), Repository("second")
    with container.test_mode(), container.override(Repository, first):
        with container.override(Repository, second):
            assert container.resolve(Repository) is second
        assert container.resolve(Repository) is first


async def test_overlapping_tasks_do_not_change_each_others_overrides(
    container: Container,
) -> None:
    ref = container.ref(Repository)
    with container.test_mode():
        service = container.resolve(Service)
        original = container.resolve(Repository)
        assert ref.value == "original"
        barrier = asyncio.Barrier(3)

        async def worker(name: str) -> None:
            repo = Repository(name)
            with container.override(Port, repo):
                await barrier.wait()
                assert container.resolve(Repository) is repo
                assert await container.aresolve(OtherPort) is repo
                assert await container.acreate(Repository) is repo
                assert service.repo is repo
                assert ref.value == name
                await barrier.wait()
                assert ref.value == name

        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            group.create_task(worker("one"))
            group.create_task(worker("two"))
            await barrier.wait()
            assert container.resolve(Repository) is original
            assert service.repo is original
            assert ref.value == "original"
            await barrier.wait()
        assert ref.value == "original"


async def test_child_inherits_snapshot_after_parent_exit(container: Container) -> None:
    ref = container.ref(Repository)
    repo = Repository("parent")

    async def child() -> None:
        assert container._test_mode
        assert ref.value == "parent"
        with container.override(Repository, Repository("child")):
            assert ref.value == "child"
        assert await container.aresolve(Repository) is repo

    with container.test_mode(), container.override(Repository, repo):
        task = asyncio.create_task(child())
    assert not container._test_mode
    assert ref.value == "original"
    await task
    assert ref.value == "original"


async def test_cancelled_override_leaves_sibling_intact(container: Container) -> None:
    started = asyncio.Event()

    async def worker() -> None:
        with container.test_mode(), container.override(Repository, Repository("other")):
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(worker())
    await asyncio.wait_for(started.wait(), 5)
    try:
        assert not container._test_mode
        assert container.resolve(Repository).value == "original"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not container._test_mode


def test_override_in_another_thread(container: Container) -> None:
    container.enable_test_mode()
    original = container.resolve(Repository)
    barrier = threading.Barrier(2, timeout=5)

    def worker() -> Repository:
        with container.override(Repository, Repository("worker")):
            barrier.wait()
            result = container.resolve(Repository)
            barrier.wait()
            return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(Context().run, worker)
        barrier.wait()
        seen = container.resolve(Repository)
        barrier.wait()
        assert future.result().value == "worker"
    assert seen is original


def test_reused_worker_follows_each_submitted_context(container: Container) -> None:
    with container.test_mode(), ThreadPoolExecutor(max_workers=1) as pool:

        def resolve(context: Context) -> Repository:
            return pool.submit(context.run, container.resolve, Repository).result(5)

        original = container.resolve(Repository)
        replacement = Repository("worker")
        # A worker created here may inherit the override for its whole lifetime.
        with container.override(Port, replacement):
            assert resolve(copy_context()) is replacement
            assert resolve(Context()) is original
        assert resolve(copy_context()) is original


@pytest.mark.parametrize("scope", ["singleton", "request"])
async def test_warm_dependency_in_constructor(scope: str) -> None:
    c = Container()
    c.register(int, lambda: 1, scope=scope)

    @c.provider(scope=scope)
    def label(value: int) -> bytes:
        return str(value).encode()

    with c.test_mode(), c.request_context():
        assert c.resolve(int) == 1
        with c.override(int, 2):
            assert c.create(bytes) == b"2"
            assert await c.acreate(bytes) == b"2"
            assert c.resolve(bytes) == b"2"
            assert await c.aresolve(bytes) == b"2"
            if scope == "singleton":
                assert Context().run(c.resolve, bytes) == b"1"
        assert c.resolve(bytes) == b"1"


def test_nested_cold_dependents_follow_their_binding() -> None:
    c = Container()
    c.register(int, lambda: 1)
    c.register(float, lambda: 1.0)

    @c.provider(scope="singleton")
    def label(value: int) -> str:
        return str(value)

    @c.provider(scope="singleton")
    def encoded(text: str) -> bytes:
        return text.encode()

    with c.test_mode():
        with c.override(int, 2):
            outer = c.resolve(bytes)
            assert outer == b"2"
            with c.override(float, 3.0):
                assert c.resolve(bytes) is outer
            with c.override(int, 4):
                assert c.resolve(bytes) == b"4"
            assert c.resolve(bytes) is outer
        assert not c.is_resolved(bytes)
        assert c.resolve(bytes) == b"1"


def test_override_resources_follow_scope_lifetime() -> None:
    closed: list[str] = []
    c = Container()
    c.register(int, lambda: 1)

    @c.provider(scope="singleton")
    def label(value: int) -> Iterator[str]:
        yield str(value)
        closed.append(str(value))

    with c.test_mode():
        with c.override(int, 2):
            assert c.resolve(str) == "2"
            assert c.is_resolved(str)
            c.release(str)
            assert not c.is_resolved(str)
            assert closed == ["2"]
            assert c.resolve(str) == "2"
            assert Context().run(c.resolve, str) == "1"
            assert c.resolve(str) == "2"
        assert c.resolve(str) == "1"
        c.close()
        c.close()
    assert closed == ["2", "1", "2"]


async def test_async_resources_in_shared_request() -> None:
    closed: list[int] = []
    c = Container()
    c.register(int, lambda: 1)

    @c.provider(scope="request")
    async def label(value: int) -> AsyncIterator[str]:
        yield str(value)
        closed.append(int(value))

    async def worker(value: int) -> None:
        with c.override(int, value):
            assert await c.aresolve(str) == str(value)

    with c.test_mode():
        async with c.arequest_context():
            await asyncio.gather(worker(2), worker(3))
            assert not closed
            assert await c.aresolve(str) == "1"
    assert closed[0] == 1
    assert sorted(closed) == [1, 2, 3]


def test_failed_start_rolls_back_override_dependents() -> None:
    c = Container()
    c.register(int, lambda: 1)

    @c.provider(scope="singleton")
    def label(value: int) -> str:
        return str(value)

    @c.provider(scope="singleton")
    def client(text: str) -> Iterator[bytes]:
        if text == "2":
            raise ValueError("unavailable")
        yield text.encode()

    with c.test_mode(), c.override(int, 2):
        with pytest.raises(ValueError, match="unavailable"):
            c.start()
        assert not c.is_resolved(str)
