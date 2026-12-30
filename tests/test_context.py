from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager

import pytest

from anydi._context import InstanceContext, SingletonContext


class TestInstanceContext:
    def test_context_owns_its_lock_before_first_use(self) -> None:
        # A first caller must never publish a different lock from its peers.
        context = InstanceContext()
        original = context._lock
        assert context.lock() is original
        assert SingletonContext().lock() is not original

    def test_singleton_slot_lifetime(self) -> None:
        context = SingletonContext()
        slot = context.slot(str)
        assert str not in context
        with pytest.raises(KeyError):
            context[str]

        context[str] = ""
        assert context[str] == slot.value == ""
        context.release(str)
        assert str not in context
        assert context.slot(str) is slot
        context.set(str, "new")
        assert slot.value == "new"

        context.discard(str)
        assert str not in context
        assert context.slot(str) is not slot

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
