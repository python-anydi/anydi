from __future__ import annotations

import contextlib
import threading
from contextvars import Token
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

import anyio.to_thread

from ._async_lock import AsyncRLock
from ._types import NOT_SET

if TYPE_CHECKING:
    from ._container import Container
    from ._resolver import CompiledResolver


class _CloseOnce:
    """A finaliser that runs once, whichever closes it first."""

    __slots__ = ("_done", "_exit")

    def __init__(self, exit_: Any) -> None:
        self._exit = exit_
        self._done = False

    def __call__(self, *exc_info: Any) -> Any:
        if self._done:
            return False
        self._done = True
        return self._exit(*exc_info)


class _ACloseOnce(_CloseOnce):
    """The same, awaited."""

    async def __call__(self, *exc_info: Any) -> Any:
        if self._done:
            return False
        self._done = True
        return await self._exit(*exc_info)


class InstanceContext:
    """A context to store instances."""

    __slots__ = (
        "_aclosers",
        "_async_lock",
        "_async_stack",
        "_closers",
        "_items",
        "_lock",
        "_stack",
    )

    def __init__(self) -> None:
        self._items: dict[Any, Any] = {}
        self._stack: contextlib.ExitStack | None = None
        self._async_stack: contextlib.AsyncExitStack | None = None
        self._lock: threading.RLock | None = None
        self._async_lock: AsyncRLock | None = None
        self._closers: dict[Any, _CloseOnce] | None = None
        self._aclosers: dict[Any, _ACloseOnce] | None = None

    def get(self, key: Any, default: Any = NOT_SET) -> Any:
        """Get an instance from the context."""
        return self._items.get(key, default)

    def set(self, key: Any, value: Any) -> None:
        """Set an instance in the context."""
        self._items[key] = value

    def enter(
        self, cm: contextlib.AbstractContextManager[Any], key: Any = NOT_SET
    ) -> Any:
        """Enter the context."""
        if self._stack is None:
            self._stack = contextlib.ExitStack()
        instance = cm.__enter__()
        closer = _CloseOnce(cm.__exit__)
        self._stack.push(closer)
        if key is not NOT_SET:
            if self._closers is None:
                self._closers = {}
            self._closers[key] = closer
        return instance

    async def aenter(
        self, cm: contextlib.AbstractAsyncContextManager[Any], key: Any = NOT_SET
    ) -> Any:
        """Enter the context asynchronously."""
        if self._async_stack is None:
            self._async_stack = contextlib.AsyncExitStack()
        instance = await cm.__aenter__()
        closer = _ACloseOnce(cm.__aexit__)
        self._async_stack.push_async_exit(closer)
        if key is not NOT_SET:
            if self._aclosers is None:
                self._aclosers = {}
            self._aclosers[key] = closer
        return instance

    def release(self, key: Any) -> None:
        """Close the instance's resource, if it has one, and forget it."""
        if self._aclosers is not None and key in self._aclosers:
            raise RuntimeError(
                f"The instance of {key} holds an asynchronous resource, which "
                "only an asynchronous close can release. Close the context "
                "with `aclose()` instead."
            )
        closer = self._closers.pop(key, None) if self._closers is not None else None
        # Dropped first: a finaliser that raises must not leave the instance
        # behind, or the next resolution hands out a closed one.
        del self[key]
        if closer is not None:
            closer(None, None, None)

    def __setitem__(self, key: Any, value: Any) -> None:
        self._items[key] = value

    def __getitem__(self, key: Any) -> Any:
        return self._items[key]

    def __contains__(self, key: Any) -> bool:
        return key in self._items

    def __delitem__(self, key: Any) -> None:
        self._items.pop(key, None)

    def __enter__(self) -> Self:
        """Enter the context."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> Any:
        """Exit the context."""
        if self._async_stack is not None:
            raise RuntimeError(
                "This context holds asynchronous resources. Close it with "
                "`aclose()`, or exit it with `async with`, so that they are "
                "closed too."
            )
        if self._stack is None:
            return False
        try:
            return self._stack.__exit__(exc_type, exc_val, exc_tb)
        finally:
            self._forget_closed()

    def close(self) -> None:
        """Close the scoped context."""
        self.__exit__(None, None, None)

    async def __aenter__(self) -> Self:
        """Enter the context asynchronously."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        """Exit the context asynchronously."""
        if self._stack is None and self._async_stack is None:
            return False
        sync_exit = False
        async_exit = False
        if self._stack is not None:
            sync_exit = await anyio.to_thread.run_sync(
                self._stack.__exit__, exc_type, exc_val, exc_tb
            )
        if self._async_stack is not None:
            async_exit = await self._async_stack.__aexit__(exc_type, exc_val, exc_tb)
        self._forget_closed()
        return bool(sync_exit) or bool(async_exit)

    async def aclose(self) -> None:
        """Close the scoped context asynchronously."""
        await self.__aexit__(None, None, None)

    def _forget_closed(self) -> None:
        """Drop the instances whose resources this context closed."""
        if self._closers is not None:
            for key in self._closers:
                del self[key]
            self._closers = None
        if self._aclosers is not None:
            for key in self._aclosers:
                del self[key]
            self._aclosers = None
        self._stack = None
        self._async_stack = None

    def lock(self) -> threading.RLock:
        """Acquire the context lock."""
        if self._lock is None:
            self._lock = threading.RLock()
        return self._lock

    def alock(self) -> AsyncRLock:
        """Acquire the context lock asynchronously."""
        if self._async_lock is None:
            self._async_lock = AsyncRLock()
        return self._async_lock


class ResolutionSlot:
    """A sync cache entry. Singleton resolvers share its value across modes."""

    __slots__ = ("compiled", "resolve", "value")

    def __init__(self) -> None:
        self.value: Any = NOT_SET
        self.compiled: CompiledResolver | None = None
        self.resolve: Any = None

    def bind(self, compiled: CompiledResolver | None) -> None:
        # Keep the callable directly accessible on transient and scoped lookups.
        self.compiled = compiled
        self.resolve = compiled.resolve if compiled is not None else None


class SingletonContext(InstanceContext):
    """Keep the slot alive across releases so compiled resolvers can reuse it."""

    __slots__ = ()

    def slot(self, key: Any) -> ResolutionSlot:
        return self._items.setdefault(key, ResolutionSlot())

    def clear_resolvers(self) -> None:
        """Forget compiled factories while preserving live singleton instances."""
        for slot in self._items.values():
            slot.bind(None)

    def discard(self, key: Any) -> None:
        """Drop the slot when the provider and its resolvers are removed."""
        slot = self._items.pop(key, None)
        if slot is not None:
            slot.value = NOT_SET
            slot.bind(None)

    def get(self, key: Any, default: Any = NOT_SET) -> Any:
        slot = self._items.get(key)
        if slot is None or (value := slot.value) is NOT_SET:
            return default
        return value

    def set(self, key: Any, value: Any) -> None:
        self.slot(key).value = value

    def __setitem__(self, key: Any, value: Any) -> None:
        self.set(key, value)

    def __getitem__(self, key: Any) -> Any:
        value = self.get(key)
        if value is NOT_SET:
            raise KeyError(key)
        return value

    def __contains__(self, key: Any) -> bool:
        return self.get(key) is not NOT_SET

    def __delitem__(self, key: Any) -> None:
        slot = self._items.get(key)
        if slot is not None:
            slot.value = NOT_SET


class ScopedContext:
    """A context manager entering and leaving a scoped instance context."""

    __slots__ = ("_container", "_context", "_isolated", "_scope", "_token", "_var")

    def __init__(
        self, container: Container, scope: str, *, isolated: bool = False
    ) -> None:
        self._container = container
        self._scope = scope
        self._isolated = isolated
        self._var = container._get_scoped_context_var(scope)
        self._context: InstanceContext | None = None
        self._token: Token[InstanceContext] | None = None

    def _enter(self) -> InstanceContext:
        if self._token is not None:
            raise RuntimeError(f"The {self._scope} context is already entered.")
        if not self._isolated:
            context = self._var.get(None)
            if context is not None:
                return context
        context = InstanceContext()
        self._token = self._var.set(context)
        self._context = context
        return context

    def __enter__(self) -> InstanceContext:
        context = self._enter()
        if self._token is not None:
            try:
                for dependency_type in self._container._scope_events[self._scope]:
                    self._container.resolve(dependency_type)
            except BaseException as exc:
                # Python skips `__exit__` when `__enter__` raises.
                self.__exit__(type(exc), exc, exc.__traceback__)
                raise
        return context

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> Any:
        token = self._token
        context = self._context
        if token is None or context is None:
            return None
        self._token = None
        self._context = None
        try:
            return context.__exit__(exc_type, exc_val, exc_tb)
        finally:
            self._var.reset(token)

    async def __aenter__(self) -> InstanceContext:
        context = self._enter()
        if self._token is not None:
            try:
                for dependency_type in self._container._scope_events[self._scope]:
                    await self._container.aresolve(dependency_type)
            except BaseException as exc:
                # Python skips `__aexit__` when `__aenter__` raises.
                await self.__aexit__(type(exc), exc, exc.__traceback__)
                raise
        return context

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> Any:
        token = self._token
        context = self._context
        if token is None or context is None:
            return None
        self._token = None
        self._context = None
        try:
            if context._async_stack is None and context._stack is None:
                return False
            return await context.__aexit__(exc_type, exc_val, exc_tb)
        finally:
            self._var.reset(token)
