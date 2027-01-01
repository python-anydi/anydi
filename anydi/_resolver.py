"""Resolver compilation module for AnyDI."""

from __future__ import annotations

import contextlib
import inspect
from contextvars import ContextVar, Token
from dataclasses import dataclass
from functools import lru_cache
from types import CodeType
from typing import TYPE_CHECKING, Any, Generic, TypeVar, cast

import anyio.to_thread
import wrapt
from typing_extensions import type_repr

from ._async_lock import acquire_thread_lock, checkpoint
from ._context import ResolutionSlot, _OverrideContext
from ._provider import Provider
from ._types import NOT_SET, is_async_context_manager, is_context_manager

if TYPE_CHECKING:
    from ._container import Container
    from ._context import InstanceContext


@lru_cache(maxsize=128)
def _compile_source(source: str) -> CodeType:
    # Only the program is reusable. Each provider supplies its own globals,
    # including the factory, defaults, context variables and singleton slots.
    return compile(source, "<string>", "exec")


def _can_call_positionally(provider: Provider) -> bool:
    cls = provider.factory
    if type(cls) is not type or cls.__new__ is not object.__new__:
        return False
    init = vars(cls).get("__init__")
    if not inspect.isfunction(init):
        return False
    code = init.__code__
    return code.co_varnames[1 : code.co_argcount] == tuple(
        param.name for param in provider.parameters
    )


class InstanceProxy(wrapt.ObjectProxy):
    """Proxy for dependency instances to enable override support."""

    def __init__(self, wrapped: Any, *, dependency_type: Any) -> None:
        super().__init__(wrapped)
        self._self_dependency_type = dependency_type

    @property
    def dependency_type(self) -> Any:
        return self._self_dependency_type

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.__wrapped__(*args, **kwargs)


# Resolvers that must always call the factory or check overrides never write here.
_EMPTY_SLOT = ResolutionSlot()


@dataclass(frozen=True, slots=True)
class CompiledResolver:
    resolve: Any
    create: Any
    singleton: ResolutionSlot = _EMPTY_SLOT
    create_locked: Any = None
    thread_only: bool = False
    scoped: tuple[ContextVar[InstanceContext], Any] | None = None


def _factory_call(provider: Provider, name: str, args: list[str]) -> str:
    if not (provider.is_class and _can_call_positionally(provider)):
        args = [
            f"{param.name}={arg}"
            for param, arg in zip(provider.parameters, args, strict=True)
        ]
    return f"{name}({', '.join(args)})"


_MAX_INLINE_NODES = 24


def _guard_creation(
    lines: list[str], start: int, *, resource: bool = False, lookup: str | None = None
) -> None:
    """Guard the emitted parameters or factory only when filling a cache."""
    body = lines[start:]
    del lines[start:]
    lines.append("    if store:")
    if resource:
        lines.extend(
            (
                "        inst = await context.begin_resource(_dependency_type)",
                "        if inst is not _NOT_SET:",
                "            return inst",
                "    try:",
            )
        )
        release = "context.end_resource(_dependency_type)"
    else:
        lines.extend(
            (
                "        lock = context.lock()",
                "        if not lock.acquire(False):",
                "            await _acquire_thread_lock(lock)",
                "    try:",
            )
        )
        if lookup is not None:
            lines.append(f"        if store and (inst := {lookup}) is not _NOT_SET:")
            lines.append("            return inst")
        release = "lock.release()"
    lines.extend("    " + line for line in body)
    lines.extend(("    finally:", "        if store:", f"            {release}"))


class _InlineCall:
    def __init__(
        self,
        container: Container,
        provider: Provider,
        index: int,
        budget: int,
        *,
        is_async: bool,
    ) -> None:
        self.container = container
        self.provider = provider
        self.index = index
        self.remaining = budget
        self.is_async = is_async
        self.keys: list[Any] = []
        self.lines: list[str] = []
        # Defer guards until the caller knows if it can lock the entire graph.
        self.sync_writes: dict[int, tuple[str, str, str]] = {}
        self.suspends = False
        self.names: dict[str, Any] = {}
        self.external: dict[str, Provider] = {}
        self.tail: Provider | None = None
        self.result = self._emit(provider, "")

    def _emit_external(self, node: Provider, indent: str) -> str:
        tag = f"{self.index}_{len(self.external)}"
        name = f"_external_{tag}"
        self.external[name] = node
        self.suspends = True
        await_ = "await " if self.is_async else ""
        call = f"{await_}{name}(container)"
        if self.provider.scope == "transient":
            return call
        value = f"external_{tag}"
        self.lines.append(f"{indent}{value} = {call}")
        return value

    def _emit_arguments(self, node: Provider, indent: str) -> list[str] | None:
        scoped = node.scope != "transient"
        args = []
        for param in node.parameters:
            child = self.container.providers.get(param.dependency_type)
            if (
                child is None
                or child is not param.provider
                or param.dependency_type in self.container.aliases
                or (scoped and node.scope == child.scope and not param.shared_scope)
            ):
                return None
            arg = self._emit(child, indent)
            if arg is None:
                return None
            args.append(arg)
        return args

    def _emit(self, node: Provider, indent: str) -> str | None:
        if not self.remaining:
            return None
        self.remaining -= 1
        if node.scope != self.provider.scope:
            return self._emit_external(node, indent)
        if (
            node.from_context
            or node.is_resource
            or (node.is_async and not self.is_async)
            or (
                node.is_class
                and (
                    is_context_manager(node.factory)
                    or is_async_context_manager(node.factory)
                )
            )
        ):
            return None

        tag = f"{self.index}_{len(self.keys)}"
        self.keys.append(node.dependency_type)
        scoped = node.scope != "transient"
        key = f"_key_{tag}"
        value = f"value_{tag}"
        if scoped:
            self.names[key] = node.dependency_type
            if node is not self.provider:
                self.lines.append(
                    f"{indent}if not items or "
                    f"({value} := items.get({key}, _NOT_SET)) is _NOT_SET:"
                )
                indent += "    "

        if not self.remaining and node.parameters:
            self.tail = node
            self.suspends = True
            await_ = "await " if self.is_async else ""
            if not scoped:
                return f"{await_}_tail_{self.index}(container)"
            args = "container, context" if self.is_async else "container, context, True"
            self.lines.append(f"{indent}{value} = {await_}_tail_{self.index}({args})")
            return value

        args = self._emit_arguments(node, indent)
        if args is None:
            return None
        factory = f"_factory_{tag}"
        self.names[factory] = node.factory
        call = _factory_call(node, factory, args)
        call = f"await {call}" if node.is_coroutine else call
        if not scoped:
            return call
        self._store(node, indent, value, key, call)
        return value

    def _store(
        self, node: Provider, indent: str, value: str, key: str, call: str
    ) -> None:
        if node.is_coroutine:
            self.suspends = True
        elif self.is_async:
            self.sync_writes[len(self.lines)] = (indent, value, key)
        self.lines.append(f"{indent}{value} = items[{key}] = {call}")

    def emit_lines(self, guarded: bool) -> list[str]:
        if guarded or not self.sync_writes:
            return self.lines
        if not self.suspends:
            # One synchronous argument of a mixed graph can still be inlined
            # under one lock, even when a sibling argument needs to await.
            assert self.result is not None
            return self._guard_inline(
                "", self.result, f"_key_{self.index}_0", self.lines
            )

        # In a mixed branch an await may separate two cache writes.
        lines = []
        for i, line in enumerate(self.lines):
            if i in self.sync_writes:
                lines.extend(self._guard_inline(*self.sync_writes[i], [line]))
            else:
                lines.append(line)
        return lines

    @staticmethod
    def _guard_inline(indent: str, value: str, key: str, body: list[str]) -> list[str]:
        return [
            f"{indent}lock = context.lock()",
            f"{indent}if not lock.acquire(False):",
            f"{indent}    await _acquire_thread_lock(lock)",
            f"{indent}try:",
            f"{indent}    if ({value} := items.get({key}, _NOT_SET)) is _NOT_SET:",
            *("        " + line for line in body),
            f"{indent}finally:",
            f"{indent}    lock.release()",
        ]


CompiledDependencies = dict[int, tuple[Provider, CompiledResolver | _InlineCall]]


@dataclass(eq=False, slots=True, weakref_slot=True)
class _Override:
    instance: Any


T = TypeVar("T")


class _ContextCache(Generic[T]):
    """Route lookups per execution context on containers used for testing."""

    def __init__(
        self, resolver: Resolver, normal: dict[Any, T], testing: dict[Any, T]
    ) -> None:
        self.resolver = resolver
        self.normal = normal
        self.testing = testing

    def _active(self) -> dict[Any, T]:
        return self.testing if self.resolver.override_mode else self.normal

    def __getitem__(self, key: Any) -> T:
        return self._active()[key]

    def __setitem__(self, key: Any, value: T) -> None:
        self._active()[key] = value

    def get(self, key: Any) -> T | None:
        return self._active().get(key)

    def __contains__(self, key: Any) -> bool:
        return key in self._active()


class Resolver:
    def __init__(self, container: Container) -> None:
        self._container = container
        # Normal caches (fast path, no override checks)
        self._cache: dict[Any, ResolutionSlot] = {}
        self._async_cache: dict[Any, CompiledResolver] = {}
        # Override caches (with override support)
        self._override_cache: dict[Any, ResolutionSlot] = {}
        self._async_override_cache: dict[Any, CompiledResolver] = {}
        self._inline_contexts: dict[Any, ContextVar[InstanceContext]] = {}
        self._dependencies: dict[Any, set[Any]] = {}
        self._overrides: ContextVar[dict[Any, _Override]] = ContextVar(
            "anydi_overrides"
        )
        self.sync_cache: dict[Any, ResolutionSlot] | _ContextCache[ResolutionSlot] = (
            self._cache
        )
        self.async_cache: (
            dict[Any, CompiledResolver] | _ContextCache[CompiledResolver]
        ) = self._async_cache

    @property
    def override_mode(self) -> bool:
        return self._container._test_mode or self._overrides.get(None) is not None

    def enable_context_caches(self) -> None:
        """Keep plain dict lookups until a container first uses test features."""
        if self.sync_cache is self._cache:
            self.async_cache = _ContextCache(
                self, self._async_cache, self._async_override_cache
            )
            self._container._async_cache = self.async_cache
            sync_cache = _ContextCache(self, self._cache, self._override_cache)
            self._container._sync_cache = sync_cache
            self.sync_cache = sync_cache

    def add_override(
        self, dependency_type: Any, instance: Any
    ) -> Token[dict[Any, _Override]]:
        """Replace one canonical binding without mutating an inherited mapping."""
        self.enable_context_caches()
        key = self._container._resolve_alias(dependency_type)
        values = self._overrides.get({}).copy()
        # Reinserting a key keeps the innermost binding last.
        values.pop(key, None)
        values[key] = _Override(instance)
        return self._overrides.set(values)

    def remove_override(self, token: Token[dict[Any, _Override]]) -> None:
        self._overrides.reset(token)

    def clear_caches(self) -> None:
        """Clear all cached resolvers."""
        self._container._singleton_context.clear_resolvers()
        self._cache.clear()
        self._async_cache.clear()
        self._override_cache.clear()
        self._async_override_cache.clear()
        self._inline_contexts.clear()
        self._dependencies.clear()

    def get_inlined(self, key: Any) -> Any:
        var = self._inline_contexts.get(key)
        if var is not None and not self.override_mode:
            context = var.get(None)
            if context is not None:
                return context._items.get(key, NOT_SET)
        return NOT_SET

    def get_cached(
        self, dependency_type: Any, *, is_async: bool
    ) -> CompiledResolver | None:
        """Get cached resolver if it exists."""
        if is_async:
            return self.async_cache.get(dependency_type)
        slot = self.sync_cache.get(dependency_type)
        return slot.compiled if slot is not None else None

    def compile(self, provider: Provider, *, is_async: bool) -> CompiledResolver:
        """Compile an optimized resolver function for the given provider."""
        cached = self.get_cached(provider.dependency_type, is_async=is_async)
        if cached is not None:
            return cached

        dependencies: CompiledDependencies = {}
        budget = (
            0
            if self.override_mode or provider.scope == "singleton"
            else _MAX_INLINE_NODES
        )
        for idx, param in enumerate(provider.parameters):
            key = param.dependency_type
            canonical = self._container.aliases.get(key, key)
            dependency = self._container.providers.get(canonical)
            if dependency is not param.provider:
                dependency = self._container._refresh_dependency(
                    provider, key, dependency
                )
                canonical = self._container.aliases.get(key, key)
            if dependency is None:
                continue
            if (
                budget
                and canonical is key
                and dependency.scope == provider.scope
                and (param.shared_scope or provider.scope == "transient")
            ):
                call = _InlineCall(
                    self._container, dependency, idx, budget, is_async=is_async
                )
                if call.result is not None:
                    if call.tail is not None:
                        tail = self.compile(call.tail, is_async=is_async)
                        call.names[f"_tail_{idx}"] = (
                            tail.resolve
                            if is_async or provider.scope == "transient"
                            else tail.create_locked
                        )
                    for name, child in call.external.items():
                        compiled = self.compile(child, is_async=is_async)
                        call.names[name] = compiled.resolve
                    budget = call.remaining
                    dependencies[idx] = dependency, call
                    continue
            dependencies[idx] = dependency, self.compile(dependency, is_async=is_async)

        compiled = self._compile_resolver(
            provider, dependencies, is_async=is_async, with_override=self.override_mode
        )

        self._cache_compiled(provider.dependency_type, compiled, is_async=is_async)
        return compiled

    def _cache_compiled(
        self, key: Any, compiled: CompiledResolver, *, is_async: bool
    ) -> None:
        # Iterate the compact reverse index without allocating a public set.
        aliases = self._container._aliases_by_canonical.get(key, ())
        if is_async:
            self.async_cache[key] = compiled
            for alias in aliases:
                self.async_cache[alias] = compiled
            return

        # A normal singleton already has a slot in the context. Other providers
        # and override mode must always dispatch to their own compiled resolver.
        slot = compiled.singleton
        if slot is _EMPTY_SLOT:
            slot = ResolutionSlot()
        slot.bind(compiled)
        self.sync_cache[key] = slot
        for alias in aliases:
            self.sync_cache[alias] = slot

    def _add_override_check(
        self, lines: list[str], *, include_not_set: bool = False
    ) -> None:
        """Add override checking code to generated resolver."""
        lines.append("    override_mode = resolver.override_mode")
        lines.append("    if override_mode:")
        if include_not_set:
            lines.append("        NOT_SET_ = _NOT_SET")
        lines.append("        override = resolver._get_override_for(_dependency_type)")
        lines.append("        if override is not NOT_SET_:")
        lines.append("            return override")

    def _add_create_call(
        self,
        lines: list[str],
        *,
        is_async: bool,
        with_override: bool,
        context: str,
        store: bool,
        defaults: str = "None",
        indent: str = "    ",
    ) -> None:
        """Add _create_instance call to generated resolver."""
        override_arg = "override_mode" if with_override else "False"
        context_arg = context or "None"
        store_arg = "True" if store else "False"

        if is_async:
            lines.append(
                f"{indent}return await _create_instance("
                f"container, {context_arg}, {store_arg}, {defaults}, {override_arg})"
            )
        else:
            lines.append(
                f"{indent}return _create_instance("
                f"container, {context_arg}, {store_arg}, {defaults}, {override_arg})"
            )

    def _register_inlined(self, scope: str, keys: list[Any]) -> None:
        var = self._container._get_scoped_context_var(scope)
        for key in keys:
            self._inline_contexts[key] = var
            # Repeated sync lookups of inlined dependencies should not raise
            # KeyError or replace an existing standalone resolver.
            self._cache.setdefault(key, _EMPTY_SLOT)

    def _synchronous_parameters(
        self,
        provider: Provider,
        dependencies: CompiledDependencies,
        with_override: bool,
    ) -> bool:
        """Can all cached children run without suspending under one thread lock?"""
        for i, (dependency, child) in dependencies.items():
            if isinstance(child, _InlineCall):
                if child.suspends:
                    return False
                continue
            param = provider.parameters[i]
            if (
                not child.thread_only
                or with_override
                or not param.shared_scope
                or param.dependency_type in self._container.aliases
                or dependency.scope != provider.scope
            ):
                return False
        return True

    def _add_parameters(
        self,
        lines: list[str],
        ns: dict[str, Any],
        provider: Provider,
        dependencies: CompiledDependencies,
        *,
        is_async: bool,
        with_override: bool,
        guarded: bool,
    ) -> None:
        await_ = "await " if is_async else ""
        for idx, param in enumerate(provider.parameters):
            key = param.dependency_type
            dependency, compiled = dependencies.get(idx, (None, None))
            # Shared-scope cache hits would bypass a child's override check.
            shared = (
                not with_override
                and param.shared_scope
                and (dependency is None or dependency.scope == provider.scope)
            )
            arg = f"arg_{idx}"
            ns[f"_name_{idx}"] = param.name
            lines.append(f"    if defaults is not None and _name_{idx} in defaults:")
            lines.append(f"        {arg} = defaults[_name_{idx}]")
            lines.append("    else:")
            indent = "        "
            if shared or with_override:
                ns[f"_type_{idx}"] = key
            if shared:
                lines.append(
                    f"        if not items or "
                    f"({arg} := items.get(_type_{idx}, _NOT_SET)) is _NOT_SET:"
                )
                indent += "    "

            if compiled is None or dependency is None:
                if param.has_default:
                    ns[f"_default_{idx}"] = param.default
                    lines.append(f"{indent}{arg} = _default_{idx}")
                else:
                    ns[f"_error_{idx}"] = (
                        f"You are attempting to get the parameter `{param.name}` with "
                        f"the annotation `{type_repr(key)}` as a dependency into "
                        f"`{provider}` which is not registered or set in the "
                        f"scoped context."
                    )
                    lines.append(f"{indent}raise LookupError(_error_{idx})")
            elif isinstance(compiled, _InlineCall):
                ns.update(compiled.names)
                if shared:
                    self._register_inlined(provider.scope, compiled.keys)
                    resolve = "aresolve" if is_async else "resolve"
                    lines.append(f"{indent}if not store:")
                    lines.append(
                        f"{indent}    {arg} = {await_}container.{resolve}(_type_{idx})"
                    )
                    lines.append(f"{indent}else:")
                    indent += "    "
                lines.extend(indent + line for line in compiled.emit_lines(guarded))
                lines.append(f"{indent}{arg} = {compiled.result}")
            else:
                ns[f"_resolve_{idx}"] = compiled.resolve
                if (
                    shared
                    and key not in self._container.aliases
                    and compiled.create_locked is not None
                    and compiled.thread_only == guarded
                ):
                    ns[f"_create_locked_{idx}"] = compiled.create_locked
                    lines.append(f"{indent}if store:")
                    lines.append(
                        f"{indent}    {arg} = {await_}_create_locked_{idx}("
                        "container, context, True)"
                    )
                    lines.append(f"{indent}else:")
                    indent += "    "
                context = "context" if shared else "None"
                lines.append(
                    f"{indent}{arg} = {await_}_resolve_{idx}(container, {context})"
                )

            if with_override:
                lines.append("    if override_mode:")
                lines.append(
                    f"        {arg} = resolver._wrap_for_override(_type_{idx}, {arg})"
                )

    def _compile_resolver(  # noqa: C901
        self,
        provider: Provider,
        dependencies: CompiledDependencies,
        *,
        is_async: bool,
        with_override: bool = False,
    ) -> CompiledResolver:
        """Compile optimized resolver functions for the given provider."""
        # Handle from_context providers with simplified code generation
        if provider.from_context:
            return self._compile_from_context_resolver(
                provider, is_async=is_async, with_override=with_override
            )

        ns: dict[str, Any] = {}
        scope = provider.scope

        async_def = "async " if is_async else ""
        create_lines = [
            f"{async_def}def _create_instance("
            "container, context=None, store=False, defaults=None, override_mode=False):"
        ]

        # An async provider can never be created synchronously
        if not is_async and provider.is_async:
            ns["_dependency_repr"] = type_repr(provider.dependency_type)
            create_lines.append(
                "    raise TypeError("
                'f"The instance for the provider `{_dependency_repr}` '
                'cannot be created in synchronous mode."'
                ")"
            )

        singleton = _EMPTY_SLOT
        if scope == "singleton":
            context = self._container._singleton_context
            singleton = context.slot(provider.dependency_type)
            ns["_slot"] = singleton
            create_lines.append("    items = context")
        elif scope != "transient":
            create_lines.append("    items = context._items")
        factory = provider.factory
        is_cm = provider.is_class and is_context_manager(factory)
        is_acm = provider.is_class and is_async_context_manager(factory)
        resource = provider.is_generator or is_cm or is_acm
        sync_params = (
            is_async
            and scope != "transient"
            and self._synchronous_parameters(provider, dependencies, with_override)
        )
        thread_only = sync_params and not provider.is_async and not resource
        start_params = len(create_lines)
        self._add_parameters(
            create_lines,
            ns,
            provider,
            dependencies,
            is_async=is_async,
            with_override=with_override,
            guarded=sync_params,
        )
        if sync_params and not thread_only and dependencies:
            # Release before entering the async factory or resource.
            _guard_creation(create_lines, start_params)
        start_factory = len(create_lines)
        if is_async and provider.is_async_generator:
            factory = contextlib.asynccontextmanager(factory)
            create_lines.append("    if context is None:")
            create_lines.append(
                "        raise ValueError("
                '"The async stack is required for async generator providers.")'
            )
        elif provider.is_generator:
            factory = contextlib.contextmanager(factory)
            create_lines.append("    if context is None:")
            create_lines.append(
                "        raise ValueError("
                '"The context is required for generator providers.")'
            )
        ns["_provider_factory"] = factory
        await_ = "await " if is_async and provider.is_coroutine else ""
        call = _factory_call(
            provider,
            "_provider_factory",
            [f"arg_{idx}" for idx in range(len(provider.parameters))],
        )
        kwargs = "defaults"
        if provider.parameters:
            entries = ", ".join(
                f"_name_{idx}: arg_{idx}" for idx in range(len(provider.parameters))
            )
            kwargs = f"{{{entries}, **defaults}}"
        create_lines.append("    if defaults is None:")
        create_lines.append(f"        inst = {await_}{call}")
        create_lines.append("    else:")
        create_lines.append(f"        inst = {await_}_provider_factory(**{kwargs})")

        if is_async and provider.is_async_generator:
            create_lines.append(
                "    inst = await context.aenter(inst, _dependency_type)"
            )
        elif provider.is_generator:
            if is_async:
                create_lines.append(
                    "    inst = await _run_sync(context.enter, inst, _dependency_type)"
                )
            else:
                create_lines.append("    inst = context.enter(inst, _dependency_type)")
        elif provider.is_class:
            # Handle context managers, the protocol is known from the class itself
            if is_async and is_acm:
                create_lines.append("    if context is not None:")
                create_lines.append(
                    "        await context.aenter(inst, _dependency_type)"
                )
            elif is_async and is_cm:
                create_lines.append("    if context is not None:")
                create_lines.append(
                    "        await _run_sync(context.enter, inst, _dependency_type)"
                )
            elif is_cm:
                create_lines.append("    if context is not None:")
                create_lines.append("        context.enter(inst, _dependency_type)")

        if scope != "transient":
            create_lines.append("    if store:")
            if with_override:
                create_lines.append("        context.set(_dependency_type, inst)")
            elif scope == "singleton":
                create_lines.append("        _slot.value = inst")
            else:
                create_lines.append("        items[_dependency_type] = inst")

        if scope != "transient":
            if resource and not is_async:
                create_lines[start_factory:start_factory] = [
                    "    if store and context._opening is not None:",
                    "        inst = context.wait_for_resource(_dependency_type)",
                    "        if inst is not _NOT_SET:",
                    "            return inst",
                ]
            elif is_async and not provider.is_async and not thread_only:
                lookup = (
                    "_slot.value"
                    if scope == "singleton" and not with_override
                    else "context.get(_dependency_type)"
                )
                _guard_creation(
                    create_lines, start_factory, resource=resource, lookup=lookup
                )

        # Wrap instance if in override mode (only for override version)
        if with_override:
            create_lines.append("    if override_mode:")
            create_lines.append(
                "        inst = resolver._post_resolve_override("
                "_dependency_type, inst, context)"
            )
        create_lines.append("    return inst")

        resolver_lines = [f"{async_def}def _resolver(container, context=None):"]
        if scope != "transient" and (scope != "singleton" or with_override):
            resolver_lines.append("    NOT_SET_ = _NOT_SET")

        if scope == "singleton":
            resolver_lines.append("    if context is None:")
            resolver_lines.append("        context = container._singleton_context")
        elif scope != "transient":
            # Custom scopes (including "request")
            # Inline context retrieval to avoid method call overhead
            resolver_lines.append("    if context is None:")
            resolver_lines.append("        try:")
            resolver_lines.append("            context = _scoped_context_var.get()")
            resolver_lines.append("        except LookupError:")
            resolver_lines.append(
                f"            raise LookupError("
                f"'The {scope} context has not been started. "
                f"Please ensure that the {scope} context is properly initialized "
                f"before attempting to use it.')"
            )

        if with_override and scope not in ("singleton", "transient"):
            resolver_lines.append("    context._ensure_open()")

        if scope == "transient" and not with_override:
            resolver_lines = ["_resolver = _create_instance"]
        elif scope == "transient":
            self._add_override_check(resolver_lines, include_not_set=True)

            self._add_create_call(
                resolver_lines,
                is_async=is_async,
                with_override=with_override,
                context="",
                store=False,
            )
        else:
            result = "inst"
            if with_override:
                self._add_override_check(resolver_lines)
                resolver_lines.append(
                    "    context = resolver.instance_context(_dependency_type, context)"
                )
                hit = "if (inst := context.get(_dependency_type)) is not NOT_SET_:"
            elif scope == "singleton":
                hit = "if (entry := _slot.entry) is not None:"
                result = "entry.value"
            else:
                resolver_lines.append("    items = context._items")
                hit = (
                    "if items and (inst := items.get(_dependency_type, NOT_SET_)) "
                    "is not NOT_SET_:"
                )
            resolver_lines.append(f"    {hit}")
            resolver_lines.append(f"        return {result}")
            if thread_only:
                resolver_lines.extend(
                    (
                        "    await _checkpoint()",
                        "    lock = context.lock()",
                        "    if not lock.acquire(False):",
                        "        await _acquire_thread_lock(lock)",
                        "    try:",
                    )
                )
            elif is_async:
                resolver_lines.extend(
                    (
                        "    lock = context.alock()",
                        "    await lock.acquire()",
                        "    try:",
                    )
                )
            else:
                if resource:
                    # Wait outside the scope lock whenever entry is already in
                    # progress. The factory checks again for nested resolutions.
                    resolver_lines.append("    if context._opening:")
                    resolver_lines.append(
                        "        context.wait_for_resource(_dependency_type)"
                    )
                resolver_lines.append("    with context.lock():")
            resolver_lines.append(f"        {hit}")
            resolver_lines.append(f"            return {result}")
            self._add_create_call(
                resolver_lines,
                is_async=is_async,
                with_override=with_override,
                context="context",
                store=True,
                indent="        ",
            )
            if is_async:
                release = "release" if thread_only else "_release_owned"
                resolver_lines.extend(("    finally:", f"        lock.{release}()"))

        create_resolver_lines = [
            f"{async_def}def _resolver_create(container, defaults=None):"
        ]
        if scope == "singleton":
            create_resolver_lines.append("    context = container._singleton_context")
        elif scope == "transient":
            create_resolver_lines.append("    context = None")
        else:
            create_resolver_lines.append(
                "    context = container._get_scoped_context(_scope)"
            )
            ns["_scope"] = scope

        if with_override:
            self._add_override_check(create_resolver_lines, include_not_set=True)

        # Determine context for create call
        context_arg = "context" if scope != "transient" else ""

        self._add_create_call(
            create_resolver_lines,
            is_async=is_async,
            with_override=with_override,
            context=context_arg,
            store=False,
            defaults="defaults",
        )

        lines = [*create_lines, "", *resolver_lines, "", *create_resolver_lines]

        src = "\n".join(lines)

        ns.update(
            _dependency_type=provider.dependency_type,
            _NOT_SET=NOT_SET,
            resolver=self,
        )

        # For custom scopes, cache the ContextVar to avoid dictionary lookups
        scoped = None
        if scope not in ("singleton", "transient"):
            var = self._container._get_scoped_context_var(scope)
            ns["_scoped_context_var"] = var
            if is_async and not with_override:
                scoped = (var, provider.dependency_type)

        # Add async-specific namespace entries
        if is_async:
            ns["_run_sync"] = anyio.to_thread.run_sync
            ns["_acquire_thread_lock"] = acquire_thread_lock
            ns["_checkpoint"] = checkpoint

        exec(_compile_source(src), ns)
        resolver = ns["_resolver"]
        creator = ns["_resolver_create"]

        create_locked = None
        if scope != "transient" and not with_override:
            create_locked = ns["_create_instance"]
        return CompiledResolver(
            resolver,
            creator,
            _EMPTY_SLOT if with_override else singleton,
            create_locked,
            thread_only,
            scoped,
        )

    def _compile_from_context_resolver(
        self, provider: Provider, *, is_async: bool, with_override: bool = False
    ) -> CompiledResolver:
        """Compile a resolver for from_context providers.

        from_context providers get their instances from the scoped context
        via context.set(), not from a factory call.
        """
        scope = provider.scope
        dependency_repr = type_repr(provider.dependency_type)

        # Build resolver function
        resolver_lines: list[str] = []
        if is_async:
            resolver_lines.append("async def _resolver(container, context=None):")
        else:
            resolver_lines.append("def _resolver(container, context=None):")

        resolver_lines.append("    NOT_SET_ = _NOT_SET")

        # Get context from context variable
        resolver_lines.append("    if context is None:")
        resolver_lines.append("        try:")
        resolver_lines.append("            context = _scoped_context_var.get()")
        resolver_lines.append("        except LookupError:")
        resolver_lines.append(
            f"            raise LookupError("
            f"'The {scope} context has not been started. "
            f"Please ensure that the {scope} context is properly initialized "
            f"before attempting to use it.')"
        )

        if with_override:
            resolver_lines.append("    context._ensure_open()")
            self._add_override_check(resolver_lines)

        # Check if instance is set in context
        resolver_lines.append(
            "    inst = context._items.get(_dependency_type, NOT_SET_)"
        )
        resolver_lines.append("    if inst is NOT_SET_:")
        resolver_lines.append(
            f"        raise LookupError("
            f"'The provider `{dependency_repr}` is registered with from_context=True "
            f"but has not been set in the {scope} context. "
            f"Please call context.set({dependency_repr}, instance) before "
            f"attempting to resolve it.')"
        )
        resolver_lines.append("    return inst")

        # Build creator function (not typically used for from_context, but needed)
        create_resolver_lines: list[str] = []
        if is_async:
            create_resolver_lines.append(
                "async def _resolver_create(container, defaults=None):"
            )
        else:
            create_resolver_lines.append(
                "def _resolver_create(container, defaults=None):"
            )
        create_resolver_lines.append(
            f"    raise TypeError("
            f"'Cannot create instance for from_context provider `{dependency_repr}`. "
            f"Use context.set() instead.')"
        )

        lines = [*resolver_lines, "", *create_resolver_lines]
        src = "\n".join(lines)

        ns: dict[str, Any] = {
            "_dependency_type": provider.dependency_type,
            "_NOT_SET": NOT_SET,
            "_scoped_context_var": self._container._get_scoped_context_var(  # type: ignore[reportPrivateUsage]
                scope
            ),
            "resolver": self,
        }

        exec(_compile_source(src), ns)
        resolver = ns["_resolver"]
        creator = ns["_resolver_create"]

        return CompiledResolver(resolver, creator)

    def _get_override_for(self, dependency_type: Any) -> Any:
        """Hook for checking if a dependency type has an override."""
        values = self._overrides.get(None)
        if values is None:
            return NOT_SET
        binding = values.get(self._container._resolve_alias(dependency_type))
        return binding.instance if binding is not None else NOT_SET

    def instance_context(self, key: Any, context: InstanceContext) -> InstanceContext:
        """Use the innermost override affecting this provider's dependency tree."""
        values = self._overrides.get(None)
        if not values:
            return context
        dependencies = self._dependencies.get(key)
        if dependencies is None:
            dependencies = self._dependencies[key] = self._dependency_keys(key)
        for dependency in reversed(values):
            if dependency in dependencies:
                return context.for_override(values[dependency], key)
        return context

    def _dependency_keys(self, key: Any) -> set[Any]:
        pending = [key]
        seen: set[Any] = set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            provider = self._container.providers.get(current)
            if provider is not None:
                pending.extend(
                    self._container._resolve_alias(p.dependency_type)
                    for p in provider.parameters
                )
        return seen

    def _wrap_for_override(self, dependency_type: Any, instance: Any) -> Any:
        """Hook for wrapping dependencies to enable override patching."""
        if isinstance(instance, InstanceProxy):
            return instance
        return InstanceProxy(instance, dependency_type=dependency_type)

    def _resolve_wrapped(self, proxy: InstanceProxy, context: Any) -> Any:
        """Resolve a wrapped dependency, preferring an override, then the context."""
        dependency_type = proxy.dependency_type
        override = self._get_override_for(dependency_type)
        if override is not NOT_SET:
            return override
        if context is not None:
            key = self._container._resolve_alias(dependency_type)
            # A different binding may be active now. Start from the original scope.
            if isinstance(context, _OverrideContext):
                context = context.parent
            if context._closed:
                # The service still owns its injected value. Never rebind it
                # to a different request after the creation scope has exited.
                return proxy.__wrapped__
            cached = self.instance_context(key, context).get(key)
            if cached is not NOT_SET:
                return cached
        return self._container.resolve(dependency_type)

    def _post_resolve_override(
        self, dependency_type: Any, instance: Any, context: Any = None
    ) -> Any:
        """Hook for patching resolved instances to support override."""
        override = self._get_override_for(dependency_type)
        if override is not NOT_SET:
            return override

        if not hasattr(instance, "__dict__") or hasattr(
            instance, "__resolver_getter__"
        ):
            return instance

        wrapped = {
            name: value
            for name, value in instance.__dict__.items()
            if isinstance(value, InstanceProxy)
        }

        def __resolver_getter__(name: str) -> Any:
            if name in wrapped:
                # The context is the one the instance was created in
                return self._resolve_wrapped(wrapped[name], context)
            raise LookupError

        # Attach the resolver getter to the instance
        instance.__resolver_getter__ = __resolver_getter__

        if not hasattr(instance.__class__, "__getattribute_patched__"):

            def __getattribute__(_self: Any, name: str) -> Any:
                # Skip the resolver getter
                if name in {"__resolver_getter__", "__class__"}:
                    return object.__getattribute__(_self, name)

                if hasattr(_self, "__resolver_getter__"):
                    try:
                        return _self.__resolver_getter__(name)
                    except LookupError:
                        pass

                # Fall back to default behavior
                return object.__getattribute__(_self, name)

            # Apply the patched resolver if wrapped attributes exist
            cast(Any, instance.__class__).__getattribute__ = __getattribute__
            instance.__class__.__getattribute_patched__ = True

        return instance
