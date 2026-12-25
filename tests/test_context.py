from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager

from anydi._context import InstanceContext


class TestInstanceContext:
    def test_close_unkeyed_resource_preserves_plain_instances(self) -> None:
        closed = []

        @contextmanager
        def resource() -> Generator[None, None, None]:
            yield
            closed.append("closed")

        context = InstanceContext()
        context.set(int, 42)
        context.enter(resource())
        context.close()
        context.close()

        assert closed == ["closed"]
        assert context.get(int) == 42

    async def test_close_unkeyed_async_resource_preserves_plain_instances(self) -> None:
        closed = []

        @asynccontextmanager
        async def resource() -> AsyncGenerator[None, None]:
            yield
            closed.append("closed")

        context = InstanceContext()
        context.set(int, 42)
        await context.aenter(resource())
        await context.aclose()
        await context.aclose()

        assert closed == ["closed"]
        assert context.get(int) == 42

    def test_setitem_and_getitem(self) -> None:
        context = InstanceContext()

        context[str] = "test_value"

        assert context[str] == "test_value"

        context[int] = 42

        assert context[int] == 42
        assert context[str] == "test_value"
