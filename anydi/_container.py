"""AnyDI core implementation module."""

from __future__ import annotations

import contextlib
import copy
import importlib
import inspect
import logging
import types
import uuid
import warnings
from collections import defaultdict, deque
from collections.abc import Callable, Generator, Iterable, Sequence
from contextvars import ContextVar
from threading import RLock
from typing import (
    Any,
    Literal,
    ParamSpec,
    Self,
    TypeVar,
    cast,
    get_args,
    get_origin,
    overload,
)

from typing_extensions import TypeForm, type_repr

from ._context import InstanceContext, ScopedContext, SingletonContext
from ._decorators import is_provided
from ._diagnostics import (
    Diagnostic,
    ValidationPaths,
    location,
    name_of,
    provider_id,
    report,
)
from ._generics import (
    bind_factory,
    generic_origin,
    generic_parameters,
    has_typevars,
    resolve_typevars,
    specialize,
    template_origin,
)
from ._graph import Graph
from ._injector import Injector
from ._marker import Marker
from ._module import ModuleDef, ModuleRegistrar
from ._provider import Provider, ProviderDef, ProviderKind, ProviderParameter
from ._ref import Ref
from ._resolver import Resolver
from ._scanner import PackageOrIterable, Scanner
from ._types import (
    NOT_SET,
    Event,
    Scope,
    is_event_type,
    is_iterator_type,
    is_none_type,
    to_list,
)

T = TypeVar("T", bound=Any)
P = ParamSpec("P")


def _factory_parameters(
    factory: Callable[..., Any],
) -> tuple[Iterable[inspect.Parameter], Any]:
    # Generic bases that contribute no constructor or signature can use
    # the same path as a plain class. Leave custom signatures to inspect.
    if type(factory) is type and (
        len(factory.__mro__) == 2 or _has_plain_generic_bases(factory)
    ):
        attrs = vars(factory)
        if (
            "__new__" not in attrs
            and "__signature__" not in attrs
            and "__wrapped__" not in attrs
        ):
            init = attrs.get("__init__")
            if (
                isinstance(init, types.FunctionType)
                and init.__code__.co_argcount
                and not hasattr(init, "__signature__")
                and not hasattr(init, "__wrapped__")
                and not hasattr(init, "__text_signature__")
            ):
                params = iter(
                    inspect.signature(init, eval_str=True).parameters.values()
                )
                next(params)
                return params, factory
            if (
                "__init__" not in attrs
                and len(factory.__mro__) > 2
                and not factory.__text_signature__
            ):
                return (), factory
    signature = inspect.signature(factory, eval_str=True)
    return signature.parameters.values(), signature.return_annotation


def _has_plain_generic_bases(factory: type[Any]) -> bool:
    if not getattr(factory, "__parameters__", ()):
        return False
    hooks = ("__init__", "__new__", "__signature__", "__wrapped__")
    return all(
        vars(base).keys().isdisjoint(hooks) and not base.__text_signature__
        for base in factory.__mro__[1:-1]
    )


class Container:
    """Register providers and resolve their dependencies.

    Pass `anydi.Provider` definitions in `providers`. The container registers
    them before it loads `modules`. Call `build()` to validate the graph.
    """

    def __init__(
        self,
        *,
        providers: Iterable[ProviderDef] | None = None,
        modules: Iterable[ModuleDef] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._providers: dict[Any, Provider] = {}
        # Only concrete providers participate in linking and compilation.
        self._templates: dict[Any, Provider] = {}
        # Closed keys by origin, with True for generated specializations.
        # Explicit keys also participate when an alias is added later.
        self._generic_keys: dict[Any, dict[Any, bool]] = defaultdict(dict)
        self._generic_lock = RLock()
        self._logger = logger or logging.getLogger(__name__)
        self._scopes: dict[str, Sequence[str]] = {
            "transient": ("transient", "singleton"),
            "singleton": ("singleton",),
        }

        self._resources: dict[str, list[Any]] = defaultdict(list)
        self._scope_events: dict[str, list[Any]] = defaultdict(list)
        self._aliases: dict[Any, Any] = {}  # alias_type → canonical_type
        # Open declarations expand into ordinary aliases as keys materialize.
        # Track generated aliases so explicit registrations can replace them.
        self._generic_aliases: dict[Any, Any] = {}
        self._generic_aliases_by_target: dict[Any, list[Any]] = defaultdict(list)
        self._generated_aliases: set[Any] = set()
        self._aliases_by_canonical: dict[Any, list[Any]] = defaultdict(list)
        self._singleton_context = SingletonContext()
        self._scoped_context: dict[str, ContextVar[InstanceContext]] = {}

        # Components
        self._resolver = Resolver(self)
        self._sync_cache = self._resolver.sync_cache
        self._async_cache = self._resolver.async_cache
        self._injector = Injector(self)
        self._modules = ModuleRegistrar(self)
        self._scanner = Scanner(self)

        # Build state
        self._ready = False
        self._inspecting = False

        # Bumped whenever instances cached by lazy references must be re-resolved
        self._epoch = 0

        # Revalidate each ref key once at build time, in declaration order.
        self._pending_refs: dict[Any, None] = {}

        # Test mode (enables override support for all resolutions)
        self._test_mode_enabled = False
        self._local_test_mode = ContextVar("anydi_test_mode", default=False)
        self._cache_refs = True

        # Register default scopes
        self.register_scope("request")

        # Register self as provider
        self.register(Container, lambda: self, scope="singleton")

        # Register providers
        providers = providers or []
        for provider in providers:
            self.register(
                provider.dependency_type,
                provider.factory,
                scope=provider.scope,
                from_context=provider.from_context,
                alias=provider.alias,
                override=False,
            )

        # Register modules
        modules = modules or []
        for module in modules:
            self.register_module(module)

    # == Container Properties ==

    @property
    def providers(self) -> dict[type[Any], Provider]:
        """Get the registered providers."""
        return self._providers

    @property
    def aliases(self) -> dict[Any, Any]:
        """Get the registered aliases."""
        return self._aliases

    @property
    def ready(self) -> bool:
        """Check if the container is ready."""
        return self._ready

    @property
    def logger(self) -> logging.Logger:
        """Get the logger instance."""
        return self._logger

    # == Context & Lifespan Management ==

    def __enter__(self) -> Self:
        """Enter the singleton context."""
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> Any:
        """Exit the singleton context."""
        self._invalidate_refs()
        return self._singleton_context.__exit__(exc_type, exc_val, exc_tb)

    def start(self) -> None:
        """Start the singleton context."""
        resources = self._resources.get("singleton")
        if not resources:
            return
        context = self._singleton_context
        with context.startup() as checkpoint:
            try:
                for dependency_type in resources:
                    self.resolve(dependency_type)
            except BaseException as exc:
                self._invalidate_refs()
                context.__exit__(type(exc), exc, exc.__traceback__, since=checkpoint)
                raise

    def close(self) -> None:
        """Close the singleton context."""
        self._invalidate_refs()
        self._singleton_context.close()

    async def __aenter__(self) -> Self:
        """Enter the singleton context."""
        await self.astart()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> bool:
        """Exit the singleton context."""
        self._invalidate_refs()
        return await self._singleton_context.__aexit__(exc_type, exc_val, exc_tb)

    async def astart(self) -> None:
        """Start the singleton context asynchronously."""
        resources = self._resources.get("singleton")
        if not resources:
            return
        context = self._singleton_context
        with context.startup() as checkpoint:
            try:
                for dependency_type in resources:
                    await self.aresolve(dependency_type)
            except BaseException as exc:
                self._invalidate_refs()
                await context.__aexit__(
                    type(exc), exc, exc.__traceback__, since=checkpoint
                )
                raise

    async def aclose(self) -> None:
        """Close the singleton context asynchronously."""
        self._invalidate_refs()
        await self._singleton_context.aclose()

    def scoped_context(self, scope: str, *, isolated: bool = False) -> ScopedContext:
        """Obtain a context manager for the specified scoped context."""
        return ScopedContext(self, scope, isolated=isolated)

    def ascoped_context(self, scope: str, *, isolated: bool = False) -> ScopedContext:
        """Obtain an async context manager for the specified scoped context."""
        return ScopedContext(self, scope, isolated=isolated)

    def request_context(self) -> ScopedContext:
        """Obtain a context manager for the request-scoped context."""
        return ScopedContext(self, "request")

    def arequest_context(self) -> ScopedContext:
        """Obtain an async context manager for the request-scoped context."""
        return ScopedContext(self, "request")

    def _get_scoped_context(self, scope: str) -> InstanceContext:
        scoped_context_var = self._get_scoped_context_var(scope)
        try:
            scoped_context = scoped_context_var.get()
        except LookupError as exc:
            raise LookupError(
                f"The {scope} context has not been started. Please ensure that "
                f"the {scope} context is properly initialized before attempting "
                "to use it."
            ) from exc
        scoped_context._ensure_open()
        return scoped_context

    def _get_scoped_context_var(self, scope: str) -> ContextVar[InstanceContext]:
        """Get the context variable for the specified scope."""
        var = self._scoped_context.get(scope)
        if var is not None:
            return var
        if scope in ("transient", "singleton"):
            raise ValueError(
                f"Cannot get context variable for reserved scope `{scope}`."
            )
        raise ValueError(
            f"Cannot get context variable for not registered scope `{scope}`. "
            f"Please register the scope first using register_scope()."
        )

    def _get_instance_context(self, scope: Scope) -> InstanceContext:
        """Get the instance context for the specified scope."""
        if scope == "singleton":
            return self._singleton_context
        return self._get_scoped_context(scope)

    # == Scopes == #

    def register_scope(
        self, scope: str, *, parents: Sequence[str] | None = None
    ) -> None:
        """Register a new scope with the specified parents."""
        # Check if the scope is reserved
        if scope in ("transient", "singleton"):
            raise ValueError(
                f"The scope `{scope}` is reserved and cannot be overridden."
            )

        # Check if the scope is already registered
        if scope in self._scopes:
            raise ValueError(f"The scope `{scope}` is already registered.")

        # Validate parents
        parents = parents or []
        for parent in parents:
            if parent not in self._scopes:
                raise ValueError(f"The parent scope `{parent}` is not registered.")

        # Register the scope
        self._scopes[scope] = tuple({scope, "singleton"} | set(parents))
        self._scoped_context[scope] = ContextVar(f"{scope}_context")

    def has_scope(self, scope: str) -> bool:
        """Check if a scope is registered."""
        return scope in self._scopes

    def get_context_scopes(self, scopes: set[Scope] | None = None) -> list[str]:  # noqa: C901
        """Return scopes that require context management in dependency order."""
        # Build execution order: singleton -> request -> custom (by depth)
        ordered = ["singleton"]
        custom_scopes: list[tuple[int, str]] = []
        has_request = False

        for scope, parents in self._scopes.items():
            if scope == "singleton":
                continue
            if scope == "request":
                has_request = True
                continue
            if scope == "transient":
                continue
            custom_scopes.append((len(parents), scope))

        if has_request:
            ordered.append("request")

        custom_scopes.sort(key=lambda item: item[0])
        ordered.extend(scope for _, scope in custom_scopes)

        # If no filter, return all scopes with contexts (transient excluded)
        if scopes is None:
            return ordered

        # Helper to add scope with its parents to needed set
        def add_scope_tree(needed: set[str], scope: str) -> None:
            if scope == "singleton":
                needed.add("singleton")
            elif scope != "transient":
                needed.update(self._scopes[scope])

        needed_scopes: set[str] = set()

        # Add injected scopes and their parents
        for scope in scopes:
            add_scope_tree(needed_scopes, scope)

        # Add scopes with resource providers and their parents
        for scope in ordered:
            if self._resources.get(scope):
                add_scope_tree(needed_scopes, scope)

        return [scope for scope in ordered if scope in needed_scopes]

    # == Provider Registry ==

    def register(
        self,
        dependency_type: Any = NOT_SET,
        factory: Callable[..., Any] | NOT_SET = NOT_SET,
        *,
        scope: Scope = "singleton",
        from_context: bool = False,
        override: bool = False,
        alias: Any = NOT_SET,
    ) -> Provider:
        """Register a provider and return its registration metadata.

        Use `anydi.Provider` to supply a definition to the container constructor.
        The metadata returned here describes the registered factory and scope.
        Register a generic class once to resolve its concrete specializations.
        Explicit registrations for a concrete type take precedence.
        """
        if self.ready and not override:
            raise RuntimeError(
                "Cannot register providers after build() has been called. "
                "All providers must be registered before building the container."
            )

        if factory is NOT_SET:
            factory = dependency_type
            if not isinstance(factory, type):
                factory = generic_origin(factory) or template_origin(factory) or factory
        provider = self._register_provider(
            dependency_type, factory, scope, from_context, override, None
        )

        # Register aliases if specified
        if alias is not NOT_SET:
            for alias_type in to_list(alias):
                self.alias(alias_type, provider.dependency_type)

        return provider

    def alias(self, alias_type: Any, canonical_type: Any, /) -> None:
        """Register an alias, matching open generic arguments by position."""
        if self.ready:
            raise RuntimeError(
                "Cannot register aliases after build() has been called. "
                "All aliases must be registered before building the container."
            )
        alias_origin = template_origin(alias_type)
        target_origin = template_origin(canonical_type)
        if alias_origin and target_origin and target_origin in self._templates:
            self._alias_template(alias_origin, target_origin)
            return
        if alias_type == canonical_type:
            raise ValueError("Alias type cannot be the same as canonical type.")
        if canonical_type not in self._providers:
            raise ValueError(
                f"Cannot create alias: provider for `{type_repr(canonical_type)}` "
                "is not registered. Register the provider first."
            )
        if alias_type in self._generated_aliases:
            self._remove_alias(alias_type)
        elif alias_type in self._aliases:
            raise ValueError(
                f"Alias `{type_repr(alias_type)}` is already registered "
                f"for `{type_repr(self._aliases[alias_type])}`."
            )
        if self._is_specialization(alias_type):
            self._discard_provider(self._providers[alias_type])
        self._add_alias(alias_type, canonical_type)
        self._invalidate_alias_caches()

    def _alias_template(self, alias: Any, target: Any) -> None:
        if alias is target:
            raise ValueError("Alias type cannot be the same as canonical type.")
        if len(generic_parameters(alias)) != len(generic_parameters(target)):
            raise ValueError("Generic alias and provider must have the same arity.")
        if (
            alias in self._generic_aliases
            or alias in self._aliases
            or alias in self._templates
        ):
            raise ValueError(f"Alias `{type_repr(alias)}` is already registered.")
        self._generic_aliases[alias] = target
        self._generic_aliases_by_target[target].append(alias)
        if target in self._providers:
            self._add_alias(alias, target)
        for key in self._generic_keys.get(target, ()):
            self._bind_generic_alias(alias, key)
        self._invalidate_alias_caches()

    def _bind_generic_alias(self, alias: Any, key: Any, requested: Any = None) -> None:
        # Keep the caller's key in the resolver cache even after typing's
        # subscription cache has evicted it.
        concrete = requested if get_origin(requested) is alias else alias[get_args(key)]
        if concrete in self._providers or concrete in self._aliases:
            return
        self._add_alias(concrete, key)
        self._generated_aliases.add(concrete)

    def _add_alias(self, alias: Any, target: Any) -> None:
        self._aliases[alias] = target
        self._aliases_by_canonical[target].append(alias)

    def _remove_alias(self, alias: Any) -> None:
        target = self._aliases.pop(alias)
        aliases = self._aliases_by_canonical[target]
        aliases.remove(alias)
        if not aliases:
            del self._aliases_by_canonical[target]
        self._generated_aliases.discard(alias)

    def _invalidate_alias_caches(self) -> None:
        # Cached resolvers include alias slots and compiled parent calls.
        if self._inspecting:
            return
        if self._sync_cache or self._async_cache:
            self._resolver.clear_caches()
        self._invalidate_refs()

    def _resolve_alias(self, dependency_type: Any) -> Any:
        """Resolve the target even before its first concrete registration."""
        if (
            self._generic_aliases
            and dependency_type not in self._aliases
            and dependency_type not in self._providers
        ):
            origin = generic_origin(dependency_type)
            if origin in self._generic_aliases:
                return self._generic_aliases[origin][get_args(dependency_type)]
        return self._aliases.get(dependency_type, dependency_type)

    def get_aliases_for(self, canonical_type: Any, /) -> set[Any]:
        """Get all aliases that point to the given canonical type."""
        return set(self._aliases_by_canonical.get(canonical_type, ()))

    def is_registered(self, dependency_type: Any, /) -> bool:
        """Check if a provider is registered for the specified dependency type."""
        canonical = self._resolve_alias(dependency_type)
        if canonical in self._providers:
            return True
        if not self._templates:
            return False
        origin = template_origin(canonical)
        return origin in self._templates or origin in self._generic_aliases

    def has_provider_for(self, dependency_type: Any, /) -> bool:
        """Check if a provider exists for the specified dependency type."""
        canonical = self._resolve_alias(dependency_type)
        if canonical in self._providers or is_provided(canonical):
            return True
        origin = generic_origin(canonical)
        return origin is not None and (origin in self._templates or is_provided(origin))

    def unregister(self, dependency_type: Any, /) -> None:
        """Unregister a provider by dependency type."""
        if not self.is_registered(dependency_type):
            raise LookupError(
                f"The provider `{type_repr(dependency_type)}` is not registered."
            )

        key = self._resolve_alias(dependency_type)
        key = template_origin(key) or key
        key = self._generic_aliases.get(key, key)
        if key in self._templates:
            self._unregister_template(key)
        if key in self._providers:
            self._discard_provider(self._providers[key])
        self._restore_generic_alias(key)
        self._resolver.clear_caches()
        self._invalidate_refs()

    def _restore_generic_alias(self, key: Any) -> None:
        # A concrete provider or explicit alias can hide an open alias.
        # Only warm targets need rebinding. Cold ones bind on first use.
        if not self._generic_aliases:
            return
        target = self._resolve_alias(key)
        if target != key and target in self._providers:
            self._bind_generic_alias(get_origin(key), target, key)

    def _unregister_template(self, key: Any) -> None:
        del self._templates[key]
        for alias in self._generic_aliases_by_target.pop(key, ()):
            del self._generic_aliases[alias]
        for concrete, generated in tuple(self._generic_keys.get(key, {}).items()):
            if generated:
                self._discard_provider(self._providers[concrete])
            else:
                # Explicit providers outlive the template, generated aliases do not.
                for alias in tuple(self._aliases_by_canonical.get(concrete, ())):
                    if alias in self._generated_aliases:
                        self._remove_alias(alias)

    def _is_specialization(self, key: Any) -> bool:
        keys = self._generic_keys.get(get_origin(key))
        return keys is not None and keys.get(key, False)

    def _discard_provider(self, provider: Provider) -> None:
        key = provider.dependency_type
        origin = get_origin(key)
        keys = self._generic_keys.get(origin)
        if keys is not None and key in keys:
            del keys[key]
            if not keys:
                del self._generic_keys[origin]
        if not self._inspecting:
            self._discard_instance(provider)
        self._delete_provider(provider)

    def _discard_instance(self, provider: Provider) -> None:
        if provider.scope == "singleton":
            self._singleton_context.discard(provider.dependency_type)
        elif provider.scope != "transient":
            try:
                context = self._get_instance_context(provider.scope)
            except LookupError:
                pass
            else:
                del context[provider.dependency_type]

    def provider(
        self, *, scope: Scope, override: bool = False, alias: Any = NOT_SET
    ) -> Callable[[Callable[P, T]], Callable[P, T]]:
        """Decorator to register a provider function with the specified scope."""

        def decorator(call: Callable[P, T]) -> Callable[P, T]:
            provider = self._register_provider(
                NOT_SET, call, scope, False, override, None
            )

            # Register aliases if specified
            for alias_type in to_list(alias):
                self.alias(alias_type, provider.dependency_type)

            return call

        return decorator

    def _register_provider(
        self,
        dependency_type: Any,
        factory: Callable[..., Any],
        scope: Scope,
        from_context: bool,
        override: bool,
        defaults: dict[str, Any] | None,
    ) -> Provider:
        provider = self._make_provider(
            dependency_type, factory, scope, from_context, override, defaults
        )
        key = provider.dependency_type
        origin = None
        if not from_context and not (type(key) is type and len(key.__mro__) == 2):
            origin = template_origin(key)
        registration = origin or key
        generated = key in self._generated_aliases or (
            key in self._providers and self._is_specialization(key)
        )
        if origin is not None and origin in self._generic_aliases:
            raise LookupError(
                f"Generic alias `{type_repr(origin)}` is already registered."
            )
        if (
            not override
            and not generated
            and (
                registration in self._providers
                or registration in self._templates
                or (registration in self._aliases and generic_origin(registration))
            )
        ):
            raise LookupError(
                f"The provider `{type_repr(registration)}` is already registered."
            )

        if generated or override:
            self._replace_binding(key, origin)

        if origin is None:
            self._set_provider(provider)
        else:
            self._register_template(origin, provider)
            if key not in self._providers:
                return provider
            provider = self._providers[key]

        if self.ready:
            if generated or (override and generic_origin(key) is not None):
                self.rebuild()
                return self._providers[key]
            provider = self._ensure_provider_resolved(provider, set())
        return provider

    def _replace_binding(self, key: Any, origin: Any) -> None:
        if key in self._aliases:
            self._remove_alias(key)
        elif key in self._providers and (origin is not None or generic_origin(key)):
            # Keep explicit aliases to a canonical key while refreshing its value.
            self._discard_instance(self._providers[key])
        self._resolver.clear_caches()
        self._invalidate_refs()

    def _register_template(self, origin: Any, provider: Provider) -> None:
        # Discovery can encounter a decorated class after its specialization.
        # Registering the same definition must preserve live instances, including
        # when discovery runs on a read-only inspection copy.
        discovered = (
            origin is provider.factory
            and not provider.is_override
            and is_provided(origin)
            and provider.scope == origin.__provided__["scope"]
        )
        refresh = (
            []
            if discovered
            else [
                key
                for key, generated in self._generic_keys.get(origin, {}).items()
                if generated
            ]
        )
        self._templates[origin] = provider
        # A bare class remains usable when its signature is self-contained.
        if provider.dependency_type is origin and not any(
            has_typevars(p.dependency_type) for p in provider.parameters
        ):
            for alias in self._generic_aliases_by_target.get(origin, ()):
                if alias not in self._aliases:
                    self._add_alias(alias, origin)
            self._set_provider(provider)
        elif origin in self._providers:
            self._discard_provider(self._providers[origin])
        # Restore concrete edges referenced by already linked consumers.
        if refresh:
            self._resolver.clear_caches()
            self._invalidate_refs()
            for concrete in refresh:
                replacement = specialize(provider, concrete)
                self._discard_instance(self._providers[concrete])
                self._set_provider(replacement, requested=concrete)
            if self.ready:
                self.rebuild()

    def _make_provider(  # noqa: C901
        self,
        dependency_type: Any,
        factory: Callable[..., Any],
        scope: Scope,
        from_context: bool,
        override: bool,
        defaults: dict[str, Any] | None,
    ) -> Provider:
        """Inspect the factory without publishing an unlinked specialization."""
        # Validate scope is registered
        if scope not in self._scopes:
            raise ValueError(
                f"The scope `{scope}` is not registered. "
                "Please register the scope first using register_scope()."
            )

        # Default factory to dependency_type if not set
        if not from_context and factory is NOT_SET:
            factory = dependency_type

        # Handle from_context providers (context-provided dependencies)
        if from_context:
            if scope in ("singleton", "transient"):
                raise ValueError(
                    f"The `from_context=True` option cannot be used with "
                    f"`{scope}` scope. Use a scoped context like 'request' instead."
                )
            if dependency_type is NOT_SET:
                raise TypeError(
                    "The `dependency_type` parameter is required when using "
                    "`from_context=True`."
                )
            provider = Provider(
                dependency_type=dependency_type,
                factory=lambda: None,
                scope=scope,
                from_context=True,
                parameters=(),
                is_class=False,
                is_coroutine=False,
                is_generator=False,
                is_async_generator=False,
                is_async=False,
                is_resource=False,
                is_override=override,
            )
        else:
            # Regular provider registration
            kind = ProviderKind.from_call(factory)
            is_class = kind == ProviderKind.CLASS
            is_coroutine = kind == ProviderKind.COROUTINE
            is_generator = kind == ProviderKind.GENERATOR
            is_async_generator = kind == ProviderKind.ASYNC_GENERATOR
            is_resource = is_generator or is_async_generator

            if scope == "transient" and is_resource:
                raise TypeError(
                    f"The resource provider `{type_repr(factory)}` is attempting "
                    "to register with a transient scope, which is not allowed."
                )

            params, return_type = _factory_parameters(factory)

            # Detect dependency_type from factory or return annotation
            if dependency_type is NOT_SET:
                dependency_type = factory if is_class else return_type
                if dependency_type is inspect.Signature.empty:
                    dependency_type = None

            # Unwrap iterator types for resources
            type_origin = get_origin(dependency_type)
            if is_iterator_type(dependency_type) or is_iterator_type(type_origin):
                args = get_args(dependency_type)
                if not args:
                    raise TypeError(
                        f"Cannot use `{type_repr(factory)}` resource type annotation "
                        "without actual type argument."
                    )
                dependency_type = args[0]
                if is_none_type(dependency_type):
                    dependency_type = type(f"Event_{uuid.uuid4().hex}", (Event,), {})

            if is_none_type(dependency_type):
                raise TypeError(
                    f"Missing `{type_repr(factory)}` provider return annotation."
                )

            # Process parameters (lazy - store without resolving dependencies)
            parameters: list[ProviderParameter] = []

            # Build TypeVar map for generic class inheritance
            typevar_map = {}
            if is_class:
                cls = cast(type[Any], factory)
                if len(cls.__mro__) > 2:
                    typevar_map = bind_factory(
                        cls, dependency_type, has_params=bool(params)
                    )

            for param in params:
                if param.annotation is inspect.Parameter.empty:
                    raise TypeError(
                        f"Missing provider `{type_repr(factory)}` "
                        f"dependency `{param.name}` annotation."
                    )
                if param.kind == inspect.Parameter.POSITIONAL_ONLY:
                    raise TypeError(
                        f"Positional-only parameters "
                        f"are not allowed in the provider `{type_repr(factory)}`."
                    )

                has_default = param.default is not inspect.Parameter.empty
                # Markers are injection markers, not real defaults
                if has_default and isinstance(param.default, Marker):
                    has_default = False
                default = param.default if has_default else NOT_SET

                # Skip parameters provided via defaults (for create() method)
                if defaults and param.name in defaults:
                    continue

                # Lazy registration: Store parameter without resolving dependencies
                parameters.append(
                    ProviderParameter(
                        dependency_type=resolve_typevars(param.annotation, typevar_map),
                        name=param.name,
                        default=default,
                        has_default=has_default,
                    )
                )

            provider = Provider(
                dependency_type=dependency_type,
                factory=factory,
                scope=scope,
                from_context=False,
                parameters=tuple(parameters),
                is_class=is_class,
                is_coroutine=is_coroutine,
                is_generator=is_generator,
                is_async_generator=is_async_generator,
                is_async=is_coroutine or is_async_generator,
                is_resource=is_resource,
                is_override=override,
            )

        return provider

    def _specialize(
        self,
        key: Any,
        requested: Any,
        *,
        path: tuple[Any, ...] = (),
        resolving: set[Any] | None = None,
    ) -> Provider | None:
        origin = generic_origin(key)
        if origin is None:
            return None
        template = self._templates.get(origin)
        if template is None:
            if not is_provided(origin):
                return None
            metadata = origin.__provided__
            template = self._make_provider(
                origin,
                origin,
                metadata["scope"],
                metadata.get("from_context", False),
                False,
                None,
            )
        with self._generic_lock:
            if key in self._providers:
                return self._providers[key]
            # Expanding cycles (A[T] -> A[list[T]]) never repeat an exact key.
            ancestors = resolving if resolving is not None else path
            try:
                if sum(get_origin(k) is origin for k in ancestors) >= 8:
                    raise ValueError(f"Unbounded generic expansion of {origin}.")
                provider = specialize(template, key)
            except (TypeError, ValueError) as exc:
                report(
                    None,
                    exc,
                    "INVALID_PROVIDER",
                    "Check generic parameters and recursion.",
                    template,
                    path=(name_of(key),),
                )
                raise
            if resolving is not None:
                provider = self._ensure_provider_resolved(provider, resolving)
            self._set_provider(provider, requested=requested)
            return provider

    def _get_provider(self, dependency_type: Any) -> Provider:
        """Get provider by dependency type, resolving aliases."""
        canonical = self._resolve_alias(dependency_type)
        try:
            return self._providers[canonical]
        except KeyError:
            raise LookupError(
                f"The provider for `{type_repr(dependency_type)}` has "
                "not been registered. Please ensure that the provider is "
                "properly registered before attempting to use it."
            ) from None

    def _get_or_register_provider(
        self, dependency_type: Any, defaults: dict[str, Any] | None = None
    ) -> Provider:
        """Get or register a provider by dependency type."""
        registered = False
        key = self._resolve_alias(dependency_type)
        provider = self._providers.get(key)
        if provider is None:
            specialized = self._specialize(key, dependency_type, resolving=set())
            if specialized is not None:
                return specialized
            if inspect.isclass(dependency_type) and is_provided(dependency_type):
                provider = self._register_provider(
                    dependency_type,
                    dependency_type,
                    dependency_type.__provided__.get("scope", "singleton"),
                    dependency_type.__provided__.get("from_context", False),
                    False,
                    defaults,
                )
                # Register aliases if specified
                if not self.ready:
                    aliases = to_list(dependency_type.__provided__.get("alias"))
                    for alias_type in aliases:
                        self.alias(alias_type, dependency_type)
                registered = True
            else:
                raise LookupError(
                    f"The provider `{type_repr(dependency_type)}` is either not "
                    "registered, not provided, or not set in the scoped context. "
                    "Please ensure that the provider is properly registered and "
                    "that the class is decorated with a scope before attempting to "
                    "use it."
                ) from None

        # Resolve dependencies:
        # - For existing providers: only if container is not built yet
        # - For newly auto-registered providers: always (even after build)
        if registered or not self.ready:
            provider = self._ensure_provider_resolved(provider, set())

        return provider

    def _ensure_provider_resolved(  # noqa: C901
        self, provider: Provider, resolving: set[Any]
    ) -> Provider:
        """Ensure dependencies are resolved, resolving on-the-fly if needed."""
        # Check if we're already resolving this provider (circular dependency)
        if provider.dependency_type in resolving:
            return provider

        # Check if already resolved by examining parameters
        # A provider is resolved if all its parameters either:
        # 1. Have a provider set (provider is not None), OR
        # 2. Have a default value, OR
        # 3. Are marked for context.set() (provider=None but in unresolved list)
        all_resolved = all(
            param.provider is not None
            or (param.has_default and generic_origin(param.dependency_type) is None)
            or (
                param.provider is None and param.shared_scope
            )  # Unresolved for context.set()
            for param in provider.parameters
        )
        if all_resolved:
            return provider

        # Mark as currently being resolved
        resolving = resolving | {provider.dependency_type}

        # Resolve dependencies for this provider
        resolved_params: list[ProviderParameter] = []

        for param in provider.parameters:
            if param.provider is not None:
                # Already resolved
                resolved_params.append(param)
                continue

            dependency_type = param.dependency_type

            # Try to resolve the dependency
            # First check if this would create a circular dependency
            key = self._resolve_alias(dependency_type)
            if key in resolving:
                raise ValueError(
                    f"Circular dependency detected: {provider} depends on "
                    f"{type_repr(dependency_type)}"
                )

            dep_provider = self._providers.get(key)
            if dep_provider is None:
                specialized = self._specialize(
                    key, dependency_type, resolving=resolving
                )
                if specialized is not None:
                    dep_provider = specialized
                elif inspect.isclass(dependency_type) and is_provided(dependency_type):
                    provided_scope = dependency_type.__provided__["scope"]
                    from_context = dependency_type.__provided__.get(
                        "from_context", False
                    )

                    # Auto-register @provided class
                    dep_provider = self._register_provider(
                        dependency_type,
                        dependency_type,
                        provided_scope,
                        from_context,
                        False,
                        None,
                    )
                    # Register aliases if specified
                    aliases = to_list(dependency_type.__provided__.get("alias"))
                    for alias_type in aliases:
                        self.alias(alias_type, dependency_type)
                    # Recursively ensure the @provided class is resolved
                    dep_provider = self._ensure_provider_resolved(
                        dep_provider, resolving
                    )
                elif param.has_default:
                    # Has default, can be missing
                    resolved_params.append(param)
                    continue
                else:
                    # Required dependency is missing
                    raise LookupError(
                        f"The provider `{provider}` depends on `{param.name}` of type "
                        f"`{type_repr(dependency_type)}`, which has not been "
                        f"registered or set. To resolve this, ensure that "
                        f"`{param.name}` is registered before resolving, "
                        f"or register it with `from_context=True` if it should be "
                        f"provided via scoped context."
                    ) from None

            if dep_provider.from_context:
                resolved_params.append(param.bind(dep_provider, provider.scope))
                continue

            # Ensure dependency is also resolved
            dep_provider = self._ensure_provider_resolved(dep_provider, resolving)

            self._check_dependency_scope(provider, dep_provider)
            resolved_params.append(param.bind(dep_provider, provider.scope))

        resolved_provider = provider.with_parameters(tuple(resolved_params))
        if provider.dependency_type in self._providers:
            self._providers[provider.dependency_type] = resolved_provider

        return resolved_provider

    def _refresh_dependency(
        self, provider: Provider, key: Any, dependency: Provider | None
    ) -> Provider | None:
        """Recheck a previously linked edge when compiling after a binding change."""
        if dependency is None:
            # Removing a concrete binding can expose a lazy generic. The
            # consumer may be requested before the generic itself.
            dependency = self._specialize(
                self._resolve_alias(key), key, resolving={provider.dependency_type}
            )
        if dependency is not None:
            self._check_dependency_scope(provider, dependency)
        return dependency

    def _check_dependency_scope(self, provider: Provider, dependency: Provider) -> None:
        if provider.scope == "transient":
            return
        allowed = self._scopes.get(provider.scope, ())
        if allowed and dependency.scope not in allowed:
            raise ValueError(
                f"The provider `{provider}` with a `{provider.scope}` scope "
                f"cannot depend on `{dependency}` with a "
                f"`{dependency.scope}` scope. Please ensure all providers are "
                f"registered with matching scopes."
            )

    def _set_provider(self, provider: Provider, *, requested: Any = None) -> None:
        """Set a provider by dependency type."""
        key = provider.dependency_type
        previous = self._providers.get(key)
        if type(key) is not type:
            origin = get_origin(key) if requested is not None else generic_origin(key)
            if origin is not None:
                self._generic_keys[origin][key] = requested is not None
                for alias in self._generic_aliases_by_target.get(origin, ()):
                    self._bind_generic_alias(alias, key, requested)
        # Publish only once the resolver can find all aliases of the key.
        self._providers[key] = provider
        if (
            previous is not None
            and previous.scope == "singleton"
            and provider.scope != "singleton"
        ):
            self._singleton_context.discard(key)
        if previous is not None and previous.is_resource:
            if provider.is_resource and previous.scope == provider.scope:
                return
            self._remove_resource(previous)
        if provider.is_resource:
            self._resources[provider.scope].append(key)
            if provider.scope != "singleton" and is_event_type(key):
                self._scope_events[provider.scope].append(key)

    def _remove_resource(self, provider: Provider) -> None:
        key = provider.dependency_type
        self._resources[provider.scope].remove(key)
        if provider.scope != "singleton" and is_event_type(key):
            self._scope_events[provider.scope].remove(key)

    def _delete_provider(self, provider: Provider) -> None:
        """Delete a provider."""
        if provider.dependency_type in self._providers:
            del self._providers[provider.dependency_type]
        if provider.is_resource:
            self._remove_resource(provider)
        # Remove aliases pointing to this provider
        for alias in self._aliases_by_canonical.pop(provider.dependency_type, ()):
            self._aliases.pop(alias, None)
            if alias in self._generated_aliases:
                self._generated_aliases.remove(alias)
            else:
                self._restore_generic_alias(alias)

    # == Instance Resolution ==

    def resolve(self, dependency_type: TypeForm[T], /) -> T:
        """Resolve an instance by dependency type using compiled sync resolver."""
        try:
            slot = self._sync_cache[dependency_type]
        except KeyError:
            pass
        else:
            entry = slot.entry
            if entry is not None:
                return entry.value
            if slot.resolve is not None:
                return slot.resolve(self)

        instance = self._resolver.get_inlined(dependency_type)
        if instance is not NOT_SET:
            return instance
        provider = self._get_or_register_provider(dependency_type)
        compiled = self._resolver.compile(provider, is_async=False)
        return compiled.resolve(self)

    async def aresolve(self, dependency_type: TypeForm[T], /) -> T:
        """Resolve an instance by dependency type asynchronously."""
        try:
            cached = self._async_cache[dependency_type]
        except KeyError:
            pass
        else:
            entry = cached.singleton.entry
            if entry is not None:
                return entry.value
            # Only normal scoped resolvers can skip the coroutine on a hit.
            # Fetch the current context on every call, including after nesting.
            if cached.scoped is not None:
                var, key = cached.scoped
                context = var.get(None)
                if context is not None:
                    items = context._items
                    if items and (instance := items.get(key, NOT_SET)) is not NOT_SET:
                        return instance
                    return await cached.resolve(self, context)
            return await cached.resolve(self)

        instance = self._resolver.get_inlined(dependency_type)
        if instance is not NOT_SET:
            return instance
        provider = self._get_or_register_provider(dependency_type)
        compiled = self._resolver.compile(provider, is_async=True)
        return await compiled.resolve(self)

    def create(self, dependency_type: TypeForm[T], /, **defaults: Any) -> T:
        """Create an instance by dependency type."""
        if not defaults:
            cached = self._resolver.get_cached(dependency_type, is_async=False)
            if cached is not None:
                return cached.create(self, None)

        provider = self._get_or_register_provider(dependency_type, defaults)
        compiled = self._resolver.compile(provider, is_async=False)
        return compiled.create(self, defaults or None)

    async def acreate(self, dependency_type: TypeForm[T], /, **defaults: Any) -> T:
        """Create an instance by dependency type asynchronously."""
        if not defaults:
            cached = self._resolver.get_cached(dependency_type, is_async=True)
            if cached is not None:
                return await cached.create(self, None)

        provider = self._get_or_register_provider(dependency_type, defaults)
        compiled = self._resolver.compile(provider, is_async=True)
        return await compiled.create(self, defaults or None)

    def is_resolved(self, dependency_type: Any, /) -> bool:
        """Check if an instance for the dependency type exists."""
        try:
            provider = self._get_provider(dependency_type)
        except LookupError:
            return False
        if provider.scope == "transient":
            return False
        context = self._get_instance_context(provider.scope)
        key = provider.dependency_type
        return key in self._resolver.instance_context(key, context)

    def release(self, dependency_type: Any, /) -> None:
        """Release an instance by dependency type."""
        provider = self._get_provider(dependency_type)
        if provider.scope == "transient":
            return None
        context = self._get_instance_context(provider.scope)
        key = provider.dependency_type
        self._resolver.instance_context(key, context).release(key)
        self._invalidate_refs()

    def reset(self) -> None:
        """Reset resolved instances."""
        self._invalidate_refs()
        failure: BaseException | None = None
        for dependency_type, provider in self._providers.items():
            if provider.scope == "transient":
                continue
            try:
                context = self._get_instance_context(provider.scope)
            except LookupError:
                continue
            try:
                self._resolver.instance_context(dependency_type, context).release(
                    dependency_type
                )
            except Exception as exc:  # the rest still resets
                failure = failure or exc
        if failure is not None:
            raise failure

    # == Lazy References ==

    def ref(self, dependency_type: TypeForm[T], /, *, cache: bool = True) -> T:
        """Create a lazy reference resolved on first attribute access."""
        self._validate_ref(dependency_type)
        self._pending_refs[dependency_type] = None
        return cast(T, Ref(self, dependency_type, cache=cache))

    def _validate_ref(
        self,
        dependency_type: Any,
        errors: list[Diagnostic] | None = None,
        *,
        reference: bool = True,
    ) -> None:
        """Validate that a dependency can be referenced."""
        # A reference needs an instance to refer to, a transient scope has none
        if reference and self._get_ref_scope(dependency_type) == "transient":
            exc = TypeError(
                f"The dependency `{type_repr(dependency_type)}` cannot be "
                "referenced: it has a `transient` scope, so every access would "
                "create a new instance. Register it as a singleton if it is "
                "stateless, or use `partial(container.resolve, "
                f"{type_repr(dependency_type)})` to create a fresh instance "
                "per call."
            )

            target = self._providers.get(self._resolve_alias(dependency_type))
            if target is None:
                raise exc
            report(
                errors,
                exc,
                "TRANSIENT_REFERENCE",
                "Reference a cached provider instead of a transient.",
                target,
                path=(provider_id(target),),
            )
            return

        root = self._resolve_alias(dependency_type)
        parents: dict[Any, Any] = {}
        stack: list[Any] = [root]
        while stack:
            canonical = stack.pop()

            provider = self._providers.get(canonical)
            # Providers registered later are re-validated by build()
            if provider is None:
                continue

            # Async singleton resources are already created by `astart()`
            if provider.is_async and not (
                provider.is_resource and provider.scope == "singleton"
            ):
                path = [provider_id(provider)]
                while canonical in parents:
                    canonical = parents[canonical]
                    path.append(provider_id(self._providers[canonical]))
                report(
                    errors,
                    TypeError(
                        f"The dependency `{type_repr(dependency_type)}` cannot be "
                        f"referenced: the provider `{provider}` is asynchronous and "
                        "cannot be resolved in synchronous mode. Make the provider "
                        "synchronous and move the asynchronous setup into a singleton "
                        "resource."
                    ),
                    "ASYNC_DEPENDENCY",
                    "Use asynchronous resolution for this provider.",
                    provider,
                    path=tuple(reversed(path)),
                )
                continue

            for param in provider.parameters:
                child = self._resolve_alias(param.dependency_type)
                if child != root and child not in parents:
                    parents[child] = canonical
                    stack.append(child)

    def _get_ref_scope(self, dependency_type: Any) -> Scope | None:
        """Get the scope of a referenced dependency, if it is known yet."""
        canonical = self._resolve_alias(dependency_type)
        provider = self._providers.get(canonical)
        if provider is not None:
            return provider.scope
        origin = generic_origin(canonical)
        if origin is not None:
            if origin in self._templates:
                return self._templates[origin].scope
            dependency_type = origin
        # `@provided` classes are only registered on first resolve
        if inspect.isclass(dependency_type) and is_provided(dependency_type):
            return dependency_type.__provided__.get("scope", "singleton")
        return None

    def _invalidate_refs(self) -> None:
        """Invalidate instances cached by lazy references."""
        self._epoch += 1

    # == Injection Utilities ==

    @overload
    def inject(self, func: Callable[P, T]) -> Callable[P, T]: ...

    @overload
    def inject(self) -> Callable[[Callable[P, T]], Callable[P, T]]: ...

    def inject(
        self, func: Callable[P, T] | None = None
    ) -> Callable[[Callable[P, T]], Callable[P, T]] | Callable[P, T]:
        """Decorator to inject dependencies into a callable."""

        def decorator(call: Callable[P, T]) -> Callable[P, T]:
            return self._injector.inject(call)

        if func is None:
            return decorator
        return decorator(func)

    def run(self, func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
        """Run the given function with injected dependencies."""
        return self._injector.inject(func)(*args, **kwargs)

    def validate_injected_parameter(
        self, parameter: inspect.Parameter, *, call: Callable[..., Any]
    ) -> tuple[Any, bool, Marker | None]:
        """Validate an injected parameter."""
        return self._injector.validate_parameter(parameter, call=call)

    # == Module Registration ==

    def register_module(self, module: ModuleDef) -> None:
        """Register a module as a callable, module type, or module instance."""
        self._modules.register(module)

    # == Package Scanning ==

    def scan(
        self,
        /,
        packages: PackageOrIterable,
        *,
        tags: Iterable[str] | None = None,
        ignore: PackageOrIterable | None = None,
    ) -> None:
        """Scan packages or modules for injection points and providers."""
        self._scanner.scan(packages=packages, tags=tags, ignore=ignore)

    # == Build ==

    def build(self) -> None:
        """Build the container by validating the complete dependency graph."""
        if self.ready:
            raise RuntimeError("Container has already been built")

        roots = (
            key
            for key in (*self._pending_refs, *self._injector.dependencies)
            if generic_origin(key) is not None
        )
        self._register_provided_dependencies(roots)
        self._validate_graph()

        for dependency_type in self._pending_refs:
            self._validate_ref(dependency_type)

        self._ready = True

    def check(self, *, sync_entry_points: Iterable[Any] = ()) -> tuple[Diagnostic, ...]:
        """Check registered providers without running factories or locking registration.

        Pass dependency types in `sync_entry_points` to validate paths you intend
        to resolve synchronously. An empty tuple means no errors were found.
        """
        roots = tuple(sync_entry_points)
        try:
            view = self._inspection(roots)
        except (ValueError, TypeError, LookupError, NameError) as exc:
            diagnostic = getattr(exc, "diagnostic", None)
            if isinstance(diagnostic, Diagnostic):
                return (diagnostic,)
            raise
        return view._check(roots)

    def _inspection(self, roots: Iterable[Any] = ()) -> Self:
        # Discovery can register decorated classes. Keep all registry changes
        # on the inspection copy, even when the original has already been built.
        view = copy.copy(self)
        view._ready = False
        view._inspecting = True
        view._providers = self._providers.copy()
        view._templates = self._templates.copy()
        view._generic_keys = defaultdict(
            dict, {k: v.copy() for k, v in self._generic_keys.items()}
        )
        view._generic_aliases_by_target = defaultdict(
            list, {k: v.copy() for k, v in self._generic_aliases_by_target.items()}
        )
        view._resources = defaultdict(
            list, {k: v.copy() for k, v in self._resources.items()}
        )
        view._generic_aliases = self._generic_aliases.copy()
        view._generated_aliases = self._generated_aliases.copy()
        view._aliases = self._aliases.copy()
        view._aliases_by_canonical = defaultdict(
            list,
            {
                key: aliases.copy()
                for key, aliases in self._aliases_by_canonical.items()
            },
        )
        view._register_provided_dependencies(
            (*self._pending_refs, *self._injector.dependencies, *roots)
        )
        return view

    def _check(self, sync_entry_points: Iterable[Any]) -> tuple[Diagnostic, ...]:
        errors: list[Diagnostic] = []
        sync = set(sync_entry_points)
        sync.update(
            k for k, required in self._injector.dependencies.items() if required
        )
        points = sync.union(self._pending_refs, self._injector.dependencies)
        for key in points:
            if self._resolve_alias(key) not in self._providers:
                name = name_of(key)
                errors.append(
                    Diagnostic(
                        "MISSING_DEPENDENCY",
                        "Register the entry point.",
                        dependency=name,
                        path=(name,),
                    )
                )
        self._validate_graph(errors)
        for key in self._pending_refs:
            self._validate_ref(key, errors)
        for key in sync.difference(self._pending_refs):
            self._validate_ref(key, errors, reference=False)
        return tuple(
            sorted(
                dict.fromkeys(errors), key=lambda d: (d.path, d.code, d.parameter or "")
            )
        )

    def rebuild(self) -> None:
        """Rebuild the container by re-validating the complete dependency graph."""
        if self._ready:
            self._ready = False
            self._resolver.clear_caches()
            self._invalidate_refs()
        self.build()

    def graph(
        self,
        output_format: Literal["tree", "mermaid", "dot", "json"] = "tree",
        *,
        full_path: bool = False,
        **kwargs: Any,
    ) -> str:
        """Draw the dependency graph."""
        if not self.ready:
            self.build()
        return Graph(self, full_path=full_path).draw(output_format, **kwargs)

    def _register_provided_dependencies(self, roots: Iterable[Any] = ()) -> None:
        """Discover decorated dependencies and aliases before linking providers."""
        pending: deque[tuple[Any, tuple[Any, ...]]] = deque((key, ()) for key in roots)
        providers = self._providers
        aliases = self._aliases
        for provider in providers.values():
            for param in provider.parameters:
                key = param.dependency_type
                if key not in providers and key not in aliases:
                    pending.append((key, ()))
        while pending:
            key, path = pending.popleft()
            if key in providers or key in aliases:
                continue
            try:
                dependency = self._specialize(self._resolve_alias(key), key, path=path)
                if dependency is not None:
                    path = (*path, dependency.dependency_type)
                elif inspect.isclass(key) and is_provided(key):
                    metadata = key.__provided__
                    dependency = self.register(
                        key,
                        scope=metadata["scope"],
                        from_context=metadata.get("from_context", False),
                        alias=metadata.get("alias"),
                    )
                else:
                    continue
            except (ValueError, TypeError, LookupError, NameError) as exc:
                if not hasattr(exc, "diagnostic"):
                    factory = generic_origin(key) or key
                    file, line = location(factory)
                    name = name_of(key)
                    exc.__dict__["diagnostic"] = Diagnostic(
                        "INVALID_PROVIDER",
                        "Check provider signatures, aliases and scopes.",
                        dependency=name,
                        provider=name_of(factory),
                        scope=getattr(factory, "__provided__", {}).get("scope"),
                        path=(*map(name_of, path), name),
                        file=file,
                        line=line,
                    )
                raise
            pending.extend((p.dependency_type, path) for p in dependency.parameters)

    def _validate_graph(self, errors: list[Diagnostic] | None = None) -> None:
        paths = ValidationPaths(self._providers, self._aliases)
        self._resolve_provider_dependencies(paths, errors)
        self._validate_scope_compatibility(paths, errors)

    def _resolve_provider_dependencies(
        self, paths: ValidationPaths, errors: list[Diagnostic] | None
    ) -> None:
        """Link providers in dependency order, rejecting cycles along the way."""
        # A shallow copy avoids growing a visited set during traversal.
        pending = self._providers.copy()
        path: dict[Any, int] = {}
        for key in self._providers:
            if key in pending:
                self._link_provider(key, pending, path, paths, errors)

    def _link_provider(
        self,
        dependency_type: Any,
        pending: dict[Any, Provider],
        path: dict[Any, int],
        paths: ValidationPaths,
        errors: list[Diagnostic] | None,
    ) -> Provider:
        provider = pending[dependency_type]
        if dependency_type in path:
            cycle = list(path)[path[dependency_type] :]
            cycle.append(dependency_type)
            cycle_path = " -> ".join(str(self._providers[key]) for key in cycle)
            report(
                errors,
                ValueError(
                    f"Circular dependency detected: {cycle_path}. "
                    f"Please restructure your dependencies to break the cycle."
                ),
                "CYCLIC_DEPENDENCY",
                "Break the circular dependency.",
                self._providers[cycle[-2]],
                path=tuple(provider_id(self._providers[key]) for key in cycle),
                requires=provider_id(provider),
            )
            return provider

        path[dependency_type] = len(path)
        parameters: list[ProviderParameter] = []
        for param in provider.parameters:
            canonical = self._aliases.get(param.dependency_type, param.dependency_type)
            dependency = self._providers.get(canonical)
            if dependency is None:
                if param.has_default:
                    parameters.append(param.bind(None, provider.scope))
                    continue
                report(
                    errors,
                    LookupError(
                        f"The provider `{provider}` depends on "
                        f"`{param.name}` of type "
                        f"`{type_repr(param.dependency_type)}`, which has not been "
                        f"registered or set. To resolve this, ensure that "
                        f"`{param.name}` is registered before calling build(), "
                        f"or register it with `from_context=True` if it should be "
                        f"provided via scoped context."
                    ),
                    "MISSING_DEPENDENCY",
                    "Register the required dependency or supply it from context.",
                    provider,
                    parameter=param.name,
                    requires=name_of(param.dependency_type),
                    path=(
                        *paths.to(dependency_type),
                        name_of(param.dependency_type),
                    ),
                )
                continue

            if canonical in pending:
                dependency = self._link_provider(
                    canonical, pending, path, paths, errors
                )
            parameters.append(param.bind(dependency, provider.scope))

        del path[dependency_type]
        del pending[dependency_type]
        if parameters:
            provider = provider.with_parameters(tuple(parameters))
            self._providers[dependency_type] = provider
        return provider

    def _validate_scope_compatibility(
        self, paths: ValidationPaths, errors: list[Diagnostic] | None
    ) -> None:
        """Validate that all dependencies have compatible scopes."""
        for provider in self._providers.values():
            scope = provider.scope

            # Skip validation for transient (can depend on anything)
            if scope == "transient":
                continue

            # Get scope hierarchy for this provider
            scope_hierarchy = (
                self._scopes.get(scope, ()) if scope != "transient" else ()
            )

            # Check each dependency
            for param in provider.parameters:
                if param.provider is None:
                    # Unresolved (allowed for scoped providers)
                    continue

                dep_scope = param.provider.scope

                # Validate scope compatibility
                if scope_hierarchy and dep_scope not in scope_hierarchy:
                    report(
                        errors,
                        ValueError(
                            f"The provider `{provider}` with a `{scope}` scope "
                            f"cannot depend on `{param.provider}` with a "
                            f"`{dep_scope}` scope. Please ensure all providers are "
                            f"registered with matching scopes."
                        ),
                        "INVALID_SCOPE",
                        "Choose compatible scopes for the provider and its dependency.",
                        provider,
                        parameter=param.name,
                        requires=provider_id(param.provider),
                        required_scope=dep_scope,
                        path=(
                            *paths.to(provider.dependency_type),
                            provider_id(param.provider),
                        ),
                    )

    # == Testing / Override Support ==

    @property
    def _test_mode(self) -> bool:
        return self._test_mode_enabled or self._local_test_mode.get()

    def enable_test_mode(self) -> None:
        """Enable test mode for all users of the container."""
        self._resolver.enable_context_caches()
        self._test_mode_enabled = True

    def disable_test_mode(self) -> None:
        """Disable container-wide test mode."""
        self._test_mode_enabled = False

    @contextlib.contextmanager
    def test_mode(self) -> Generator[None, None, None]:
        """Enable test mode in the current execution context."""
        self._resolver.enable_context_caches()
        token = self._local_test_mode.set(True)
        try:
            yield
        finally:
            self._local_test_mode.reset(token)

    @contextlib.contextmanager
    def override(
        self,
        dependency_type: Any,
        /,
        instance: Any,
    ) -> Generator[None, None, None]:
        """Override a dependency with a specific instance for testing."""
        if not self._test_mode:
            warnings.warn(
                "Using override() without enabling test mode. "
                "Consider using `with container.test_mode():` for consistent behavior.",
                UserWarning,
                stacklevel=2,
            )

        if dependency_type is NOT_SET:
            raise TypeError("override() missing required argument: 'dependency_type'")

        if instance is NOT_SET:
            raise TypeError("override() missing required argument: 'instance'")

        if not self.has_provider_for(dependency_type):
            raise LookupError(
                f"The provider `{type_repr(dependency_type)}` is not registered."
            )
        # A reference can be shared by tasks that inherited different overrides.
        # Once this container uses overrides, consult its resolver on each read.
        if self._cache_refs:
            self._cache_refs = False
            self._invalidate_refs()
        token = self._resolver.add_override(dependency_type, instance)
        try:
            yield
        finally:
            self._resolver.remove_override(token)


def import_container(container_path: str) -> Container:
    """Import container from a string path."""
    # Replace colon with dot for unified processing
    container_path = container_path.replace(":", ".")

    try:
        module_path, attr_name = container_path.rsplit(".", 1)
    except ValueError as exc:
        raise ImportError(
            f"Invalid container path '{container_path}'. "
            "Expected format: 'module.path:attribute' or 'module.path.attribute'"
        ) from exc

    try:
        module = importlib.import_module(module_path)
    except ImportError as exc:
        raise ImportError(
            f"Failed to import module '{module_path}' "
            f"from container path '{container_path}'"
        ) from exc

    try:
        container_or_factory = getattr(module, attr_name)
    except AttributeError as exc:
        raise ImportError(
            f"Module '{module_path}' has no attribute '{attr_name}'"
        ) from exc

    # If it's a callable (factory), call it
    if callable(container_or_factory) and not isinstance(
        container_or_factory, Container
    ):
        container = container_or_factory()
    else:
        container = container_or_factory

    if not isinstance(container, Container):
        raise ImportError(
            f"Expected Container instance, got {type(container).__name__} "
            f"from '{container_path}'"
        )

    return container
