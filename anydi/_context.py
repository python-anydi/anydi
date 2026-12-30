from __future__ import annotations

import contextlib
import threading
from _thread import RLock
from collections.abc import Generator
from contextvars import Token
from functools import partial
from types import TracebackType
from typing import TYPE_CHECKING, Any, Never, Self
from weakref import WeakKeyDictionary

import anyio.to_thread

from ._async_lock import AsyncRLock, acquire_thread_lock
from ._types import NOT_SET

if TYPE_CHECKING:
    from ._container import Container
    from ._resolver import CompiledResolver


async def _exit_sync_stack(stack: contextlib.ExitStack, *exc_info: Any) -> Any:
    # A cancelled AnyIO scope can prevent the worker from starting at all.
    with anyio.CancelScope(shield=True):
        return await anyio.to_thread.run_sync(stack.__exit__, *exc_info)


class _CloseOnce:
    """A finaliser that runs once, whichever closes it first."""

    __slots__ = ("_done", "_exit", "key", "owner")

    def __init__(self, exit_: Any, key: Any) -> None:
        self.owner: InstanceContext | None = None
        self.key = key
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


class _ClosedItems(dict[Any, Any]):
    """Reject lookups in inherited contexts without slowing down live cache hits."""

    def _reject(self, *args: Any, **kwargs: Any) -> Never:
        raise LookupError("The scope has closed. Open a new scope in this task.")

    # Compiled resolvers test the cache before reading it. Inlined and
    # from_context dependencies call get() directly.
    __bool__ = __contains__ = __getitem__ = __setitem__ = get = _reject


_CLOSED = _ClosedItems()


class InstanceContext:
    """A context to store instances."""

    __slots__ = (
        "_async_lock",
        "_closers",
        "_closing",
        "_items",
        "_lock",
        "_opening",
        "_overlays",
        "_stack",
    )

    def __init__(self, lock: threading.RLock | None = None) -> None:
        self._items: dict[Any, Any] = {}
        self._closing = False
        self._overlays: WeakKeyDictionary[Any, InstanceContext] | None = None
        self._stack: list[_CloseOnce] | None = None
        # Publish one lock with the context, before any thread can resolve.
        self._lock = RLock() if lock is None else lock
        self._async_lock: AsyncRLock | None = None
        self._closers: dict[Any, _CloseOnce] | None = None
        self._opening: dict[Any, tuple[int, threading.Lock]] | None = None

    @property
    def _closed(self) -> bool:
        return self._items is _CLOSED

    def _ensure_open(self) -> None:
        if self._items is _CLOSED:
            _CLOSED._reject()

    def for_override(self, binding: Any, key: Any) -> InstanceContext:
        """Keep cold dependent values local to their binding and original scope."""
        overlay = self._overlays.get(binding) if self._overlays else None
        if overlay is not None and key in overlay:
            return overlay
        if key in self:
            return self
        if overlay is not None:
            return overlay
        with self.lock():
            if self._overlays is None:
                self._overlays = WeakKeyDictionary()
            return self._overlays.setdefault(binding, _OverrideContext(self))

    def get(self, key: Any, default: Any = NOT_SET) -> Any:
        """Get an instance from the context."""
        return self._items.get(key, default)

    def set(self, key: Any, value: Any) -> None:
        """Set an instance in the context."""
        self._items[key] = value

    def _accepts_resources(self) -> bool:
        # Cleanup may still read existing dependencies, but the exit stack
        # can no longer take ownership of another resource.
        return not self._closing and self._items is not _CLOSED

    def enter(
        self, cm: contextlib.AbstractContextManager[Any], key: Any = NOT_SET
    ) -> Any:
        """Enter the context."""
        if not self._accepts_resources():
            _CLOSED._reject()
        instance = cm.__enter__()
        if not self._accepts_resources():
            cm.__exit__(None, None, None)
            _CLOSED._reject()
        self._push(_CloseOnce(cm.__exit__, key))
        return instance

    async def aenter(
        self, cm: contextlib.AbstractAsyncContextManager[Any], key: Any = NOT_SET
    ) -> Any:
        """Enter the context asynchronously."""
        if not self._accepts_resources():
            _CLOSED._reject()
        instance = await cm.__aenter__()
        if not self._accepts_resources():
            await cm.__aexit__(None, None, None)
            _CLOSED._reject()
        self._push(_ACloseOnce(cm.__aexit__, key))
        return instance

    def _push(self, closer: _CloseOnce) -> None:
        if self._stack is None:
            self._stack = []
        self._stack.append(closer)
        if closer.key is not NOT_SET:
            if self._closers is None:
                self._closers = {}
            self._closers[closer.key] = closer

    def release(self, key: Any) -> None:
        """Close the instance's resource, if it has one, and forget it."""
        if self._closers and isinstance(self._closers.get(key), _ACloseOnce):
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
        *,
        since: int = 0,
    ) -> Any:
        """Exit the context."""
        if not self._stack or len(self._stack) == since:
            return False
        closers = self._stack[since:]
        if any(isinstance(closer, _ACloseOnce) for closer in closers):
            raise RuntimeError(
                "This context holds asynchronous resources. Close it with "
                "`aclose()`, or exit it with `async with`, so that they are "
                "closed too."
            )
        del self._stack[since:]
        stack = contextlib.ExitStack()
        for closer in closers:
            stack.push(closer)
        try:
            return stack.__exit__(exc_type, exc_val, exc_tb)
        finally:
            self._forget_closed(closers)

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
        *,
        since: int = 0,
    ) -> bool:
        """Exit the context asynchronously."""
        if not self._stack or len(self._stack) == since:
            return False
        closers = self._stack[since:]
        del self._stack[since:]
        stack = contextlib.AsyncExitStack()
        # Run consecutive synchronous exits in one worker call, keeping their
        # place between asynchronous exits and preserving exception handling.
        sync_stack = None
        for closer in closers:
            if isinstance(closer, _ACloseOnce):
                stack.push_async_exit(closer)
                sync_stack = None
            else:
                if sync_stack is None:
                    sync_stack = contextlib.ExitStack()
                    stack.push_async_exit(partial(_exit_sync_stack, sync_stack))
                sync_stack.push(closer)
        try:
            return bool(await stack.__aexit__(exc_type, exc_val, exc_tb))
        finally:
            self._forget_closed(closers)

    async def aclose(self) -> None:
        """Close the scoped context asynchronously."""
        await self.__aexit__(None, None, None)

    def _forget_closed(self, closers: list[_CloseOnce]) -> None:
        """Drop only the instances whose resources this context closed."""
        for closer in closers:
            owner = closer.owner or self
            if owner._closers and owner._closers.get(closer.key) is closer:
                del owner[closer.key]
                del owner._closers[closer.key]

    async def begin_resource(self, key: Any) -> Any:
        """Reserve a resource under the scope lock before yielding to its entry."""
        lock = self.lock()
        await acquire_thread_lock(lock)
        try:
            instance = self.get(key)
            if instance is NOT_SET:
                if self._opening is None:
                    self._opening = {}
                done = threading.Lock()
                done.acquire()
                self._opening[key] = (threading.get_ident(), done)
            return instance
        finally:
            lock.release()

    def end_resource(self, key: Any) -> None:
        # A synchronous waiter can hold the scope lock. Signal it directly.
        assert self._opening is not None
        self._opening.pop(key)[1].release()

    def wait_for_resource(self, key: Any) -> Any:
        """Wait for async entry from another thread and recheck the cache."""
        pending = self._opening.get(key) if self._opening else None
        if pending is not None:
            owner, done = pending
            if owner == threading.get_ident():
                raise RuntimeError(
                    "This resource is opening on the current event loop. "
                    "Use `await container.aresolve(...)` to wait for it."
                )
            with done:
                pass
        return self.get(key)

    def lock(self) -> threading.RLock:
        """Return the lock shared by resolutions in this context."""
        return self._lock

    def alock(self) -> AsyncRLock:
        """Acquire the context lock asynchronously."""
        if self._async_lock is None:
            self._async_lock = AsyncRLock()
        return self._async_lock


class _OverrideContext(InstanceContext):
    """Keep cleanup in acquisition order on the original scope's stack."""

    __slots__ = ("parent",)

    def __init__(self, parent: InstanceContext) -> None:
        super().__init__(parent.lock())
        self.parent = parent

    def _accepts_resources(self) -> bool:
        return self.parent._accepts_resources()

    def alock(self) -> AsyncRLock:
        return self.parent.alock()

    def _push(self, closer: _CloseOnce) -> None:
        if self.parent._stack is None:
            self.parent._stack = []
        self._stack = self.parent._stack
        closer.owner = self
        super()._push(closer)


class _CachedValue:
    """Publish once so readers can return the shared instance directly."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value


class ResolutionSlot:
    """A sync cache entry. Singleton resolvers share its value across modes."""

    __slots__ = ("compiled", "entry", "resolve")

    def __init__(self) -> None:
        # A single read captures both presence and the value, including None.
        self.entry: _CachedValue | None = None
        self.compiled: CompiledResolver | None = None
        self.resolve: Any = None

    @property
    def value(self) -> Any:
        entry = self.entry
        return NOT_SET if entry is None else entry.value

    @value.setter
    def value(self, instance: Any) -> None:
        self.entry = None if instance is NOT_SET else _CachedValue(instance)

    def bind(self, compiled: CompiledResolver | None) -> None:
        # Keep the callable directly accessible on transient and scoped lookups.
        self.compiled = compiled
        self.resolve = compiled.resolve if compiled is not None else None


class SingletonContext(InstanceContext):
    """Keep the slot alive across releases so compiled resolvers can reuse it."""

    __slots__ = ()

    @contextlib.contextmanager
    def startup(self) -> Generator[int, None, None]:
        """Track the resources and instances that predate this startup."""
        existing = {
            key for key, slot in self._items.items() if slot.value is not NOT_SET
        }
        overlay_keys = (
            {ctx: set(ctx._items) for ctx in self._overlays.values()}
            if self._overlays
            else {}
        )
        try:
            yield len(self._stack) if self._stack else 0
        except BaseException:
            # A newly cached service may still point to a resource we just closed.
            for key, slot in self._items.items():
                if key not in existing:
                    slot.value = NOT_SET
            if self._overlays:
                for ctx in self._overlays.values():
                    for key in ctx._items.keys() - overlay_keys.get(ctx, set()):
                        del ctx[key]
            raise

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
        self._var = (
            container._scoped_context["request"]
            if scope == "request"
            else container._get_scoped_context_var(scope)
        )
        self._context: InstanceContext | None = None
        self._token: Token[InstanceContext] | None = None

    def _enter(self) -> InstanceContext:
        if self._token is not None:
            raise RuntimeError(f"The {self._scope} context is already entered.")
        if not self._isolated:
            context = self._var.get(None)
            if context is not None and context._items is not _CLOSED:
                return context
        context = InstanceContext()
        self._token = self._var.set(context)
        self._context = context
        return context

    def __enter__(self) -> InstanceContext:
        context = self._enter()
        if (
            self._container._scope_events
            and self._token is not None
            and (events := self._container._scope_events.get(self._scope))
        ):
            try:
                for dependency_type in events:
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
            if not context._stack:
                return False
            context._closing = True
            return context.__exit__(exc_type, exc_val, exc_tb)
        finally:
            context._items = _CLOSED
            context._overlays = None
            self._var.reset(token)

    async def __aenter__(self) -> InstanceContext:
        context = self._enter()
        if (
            self._container._scope_events
            and self._token is not None
            and (events := self._container._scope_events.get(self._scope))
        ):
            try:
                for dependency_type in events:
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
            if not context._stack:
                return False
            context._closing = True
            return await context.__aexit__(exc_type, exc_val, exc_tb)
        finally:
            context._items = _CLOSED
            context._overlays = None
            self._var.reset(token)
