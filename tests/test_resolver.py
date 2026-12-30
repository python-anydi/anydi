import asyncio
import gc
import weakref
from collections.abc import AsyncIterator, Iterator
from typing import Any, Self

import pytest
from pytest_mock import MockerFixture

import anydi._types
from anydi import Container
from anydi._provider import Provider, ProviderParameter
from anydi._resolver import InstanceProxy, _compile_source
from anydi._types import NOT_SET as ANYDI_NOT_SET


class TestResolver:
    async def test_reused_code_keeps_provider_names_and_contexts_local(self) -> None:
        class A:
            def __init__(self, left: str) -> None:
                self.left = left

        class B:
            def __init__(self, right: str) -> None:
                self.right = right

        first = Container()
        second = Container()
        first.register(str, lambda: "one", scope="request")
        second.register(str, lambda: "two", scope="request")
        first.register(A, scope="request")
        second.register(B, scope="request")
        async with first.arequest_context(), second.arequest_context():
            assert (await first.aresolve(A)).left == "one"
            misses = _compile_source.cache_info().misses
            assert (await second.aresolve(B)).right == "two"
            assert _compile_source.cache_info().misses == misses
            assert (await first.acreate(A, left="custom")).left == "custom"
            assert (await second.acreate(B, right="other")).right == "other"
            assert first.create(A, left="custom").left == "custom"
            assert second.create(B, right="other").right == "other"
            assert first.resolve(A).left == "one"
            assert second.resolve(B).right == "two"

    def test_compiled_code_does_not_keep_container_alive(self) -> None:
        class Service: ...

        with Container() as container:
            container.register(Service, scope="singleton")
            service = weakref.ref(container.resolve(Service))
            owner = weakref.ref(container)
        del container
        gc.collect()
        assert owner() is None
        assert service() is None

    @pytest.mark.parametrize("scope", ["request", "custom"])
    async def test_warm_scoped_alias_follows_active_context(self, scope: str) -> None:
        class Port: ...

        class Service(Port): ...

        container = Container()
        container.register_scope("custom")
        container.register(Service, scope=scope, alias=Port)
        container.build()
        async with container.ascoped_context(scope) as outer:
            first = await container.aresolve(Service)
            outer.set(Port, Service())
            assert await container.aresolve(Port) is first
            async with container.ascoped_context(scope, isolated=True):
                inner = await container.aresolve(Port)
                assert inner is not first
                assert await container.aresolve(Service) is inner
            assert await container.aresolve(Port) is first
            with container.test_mode(), container.override(Port, inner):
                assert await container.aresolve(Service) is inner
            assert await container.aresolve(Port) is first
            container.release(Port)
            assert await container.aresolve(Service) is not first
        with pytest.raises(LookupError, match="has not been started"):
            await container.aresolve(Port)

    async def test_rebuild_keeps_singleton_but_drops_compiled_factory(self) -> None:
        class Service:
            pass

        container = Container()
        container.register(Service, scope="singleton")
        container.build()
        shared = container.resolve(Service)
        slot = container._singleton_context.slot(Service)
        assert slot.compiled is not None
        assert await container.aresolve(Service) is shared

        container.rebuild()
        assert slot.compiled is None
        assert slot.resolve is None
        assert await container.aresolve(Service) is shared
        assert container.resolve(Service) is shared
        assert container.create(Service) is not shared
        assert container.resolve(Service) is shared

    def test_override_does_not_replace_warm_singleton_factory(self) -> None:
        class Service:
            pass

        container = Container()
        container.register(Service, scope="singleton")
        original = container.resolve(Service)
        replacement = Service()
        with container.test_mode(), container.override(Service, replacement):
            assert container.resolve(Service) is replacement
            assert container.create(Service) is replacement
            assert container.resolve(Service) is replacement
        assert container.resolve(Service) is original
        assert container.create(Service) is not replacement

    async def test_warm_singleton_replaced_by_transient(self) -> None:
        class Service:
            pass

        container = Container()
        container.register(Service, scope="singleton")
        original = container.resolve(Service)
        assert await container.aresolve(Service) is original

        container.register(Service, scope="transient", override=True)
        first = container.resolve(Service)
        second = await container.aresolve(Service)
        assert first is not original
        assert second is not original
        assert container.resolve(Service) is not first
        assert await container.aresolve(Service) is not second

        container.register(Service, scope="singleton", override=True)
        replacement = await container.aresolve(Service)
        assert replacement is not original
        assert container.resolve(Service) is replacement

    async def test_create_does_not_populate_or_replace_singleton(self) -> None:
        class Service:
            pass

        container = Container()
        container.register(Service, scope="singleton")
        separate = container.create(Service)
        assert not container.is_resolved(Service)
        shared = await container.aresolve(Service)
        assert shared is not separate
        assert await container.acreate(Service) is not shared
        assert container.resolve(Service) is shared
        assert await container.aresolve(Service) is shared

    async def test_singleton_resource_reopened_after_close(self) -> None:
        container = Container()
        closed = []

        @container.provider(scope="singleton")
        def resource() -> Iterator[object]:
            instance = object()
            yield instance
            closed.append(instance)

        first = container.resolve(object)
        assert await container.aresolve(object) is first
        container.close()
        assert closed == [first]
        assert not container.is_resolved(object)
        second = await container.aresolve(object)
        assert second is not first
        assert container.resolve(object) is second
        await container.aclose()
        assert closed == [first, second]
        assert not container.is_resolved(object)

    async def test_singleton_alias_after_release_and_reset(self) -> None:
        class Base:
            pass

        class Service(Base):
            pass

        container = Container()
        container.register(Service, scope="singleton", alias=Base)
        first = container.resolve(Base)
        assert await container.aresolve(Base) is first
        assert container.resolve(Service) is first
        assert await container.aresolve(Service) is first

        container.release(Service)
        second = await container.aresolve(Base)
        assert second is not first
        assert container.resolve(Base) is second
        with container.test_mode(), container.override(Service, first):
            assert container.resolve(Base) is first
            assert await container.aresolve(Base) is first
        assert await container.aresolve(Base) is second

        container.reset()
        third = container.resolve(Base)
        assert third is not second
        assert await container.aresolve(Service) is third

    @pytest.mark.parametrize("scope", ["request", "singleton"])
    async def test_waiter_retries_after_factory_cancellation(self, scope: str) -> None:
        container = Container()
        started = asyncio.Event()

        @container.provider(scope=scope)
        async def service() -> int:
            if not started.is_set():
                started.set()
                await asyncio.Event().wait()
            return 42

        async with asyncio.timeout(2), container.arequest_context():
            owner = asyncio.create_task(container.aresolve(int))
            await started.wait()
            waiter = asyncio.create_task(container.aresolve(int))
            await asyncio.sleep(0)
            assert not waiter.done()
            owner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await owner
            assert await waiter == 42
            assert await container.aresolve(int) == 42

    @pytest.mark.parametrize("scope", ["request", "transient"])
    @pytest.mark.parametrize("limit", [2, 4])
    async def test_mixed_scope_factory_order_and_release(
        self, scope: str, limit: int, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("anydi._resolver._MAX_INLINE_NODES", limit)
        container = Container()
        calls = []

        @container.provider(scope="singleton")
        def prefix() -> str:
            calls.append("prefix")
            return "item"

        @container.provider(scope=scope)
        def number() -> int:
            calls.append("number")
            return 7

        @container.provider(scope="singleton")
        def suffix() -> bytes:
            calls.append("suffix")
            return b"!"

        @container.provider(scope=scope)
        def label(name: str, value: int, end: bytes) -> tuple[str, int, bytes]:
            return name, value, end

        @container.provider(scope=scope)
        def render(parts: tuple[str, int, bytes]) -> list[str]:
            return [parts[0], str(parts[1]), parts[2].decode()]

        for _ in range(2):
            async with container.arequest_context():
                assert await container.aresolve(list[str]) == ["item", "7", "!"]
        assert calls == ["prefix", "number", "suffix", "number"]
        cached = tuple[str, int, bytes] in container._resolver.async_cache
        assert cached == (limit < 4)

        container.release(str)
        with container.request_context():
            assert container.resolve(list[str]) == ["item", "7", "!"]
        assert calls[4:] == ["prefix", "number"]

    def test_nested_provider_with_unregistered_default(self) -> None:
        container = Container()

        @container.provider(scope="transient")
        def message(value: int = 7) -> str:
            return str(value)

        @container.provider(scope="transient")
        def encode(value: str) -> bytes:
            return value.encode()

        assert container.resolve(bytes) == b"7"

    def test_graph_with_context_and_singleton_dependencies(self) -> None:
        container = Container()
        container.register(int, scope="request", from_context=True)
        container.register(str, lambda: "item", scope="singleton")

        @container.provider(scope="request")
        def quantity(value: int) -> float:
            return float(value)

        @container.provider(scope="request")
        def label(name: str) -> bytes:
            return name.encode()

        @container.provider(scope="request")
        def result(count: float, key: bytes) -> tuple[float, bytes]:
            return count, key

        for value in (1, 2):
            with container.request_context() as context:
                context.set(int, value)
                assert container.resolve(tuple[float, bytes]) == (value, b"item")

    @pytest.mark.parametrize("scope", ["request", "transient"])
    async def test_graph_split_at_inline_limit(
        self, scope: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("anydi._resolver._MAX_INLINE_NODES", 2)
        container = Container()
        container.register(int, lambda: 5, scope=scope)

        @container.provider(scope=scope)
        async def double(value: int) -> float:
            return value * 2.0

        @container.provider(scope=scope)
        def message(value: float) -> str:
            return str(value)

        @container.provider(scope=scope)
        def encode(value: str) -> bytes:
            return value.encode()

        async with container.arequest_context():
            assert await container.aresolve(bytes) == b"10.0"
            assert container.is_resolved(float) == (scope == "request")

        async with container.arequest_context() as context:
            context.set(float, 7.0)
            expected = b"7.0" if scope == "request" else b"10.0"
            assert await container.aresolve(bytes) == expected

    async def test_shared_child_in_partially_cached_graph(self) -> None:
        class Session:
            pass

        class Left:
            def __init__(self, session: Session) -> None:
                self.session = session

        class Right:
            def __init__(self, *, session: Session) -> None:
                self.session = session

        class Both:
            def __init__(self, left: Left, right: Right) -> None:
                self.left = left
                self.right = right

        container = Container()
        created = []

        @container.provider(scope="request")
        async def session() -> Session:
            await asyncio.sleep(0)
            instance = Session()
            created.append(instance)
            return instance

        for cls in (Left, Right, Both):
            container.register(cls, scope="request")

        async with container.arequest_context():
            first = await container.aresolve(Both)
            assert first.left.session is first.right.session
            assert await container.aresolve(Session) is first.left.session
            assert container.resolve(Left) is first.left
            assert created == [first.left.session]

        async with container.arequest_context() as context:
            left = Left(Session())
            context.set(Left, left)
            second = await container.aresolve(Both)
            assert second.left is left
            assert created == [first.left.session, second.right.session]

    async def test_repeated_transient_arguments_are_independent(self) -> None:
        class Item:
            pass

        class Pair:
            def __init__(self, a: Item, b: Item) -> None:
                self.a = a
                self.b = b

        container = Container()
        container.register(Item, scope="transient")
        container.register(Pair, scope="transient")
        first = container.resolve(Pair)
        assert first.a is not first.b
        second = await container.acreate(Pair, a=first.a)
        assert second.a is first.a
        assert second.b is not first.b

    def test_scoped_child_after_release_override_and_replacement(self) -> None:
        container = Container()
        container.register(int, lambda: 1, scope="request")

        @container.provider(scope="request")
        def message(value: int) -> str:
            return str(value)

        with container.request_context():
            assert container.resolve(str) == "1"
            with container.test_mode(), container.override(int, 2):
                assert container.resolve(int) == 2
            assert container.resolve(int) == 1
            container.release(int)
            assert container.resolve(int) == 1

        container.register(int, lambda: 3, scope="request", override=True)
        with container.request_context():
            assert container.resolve(str) == "3"

    @pytest.mark.parametrize("build", [True, False])
    async def test_mixed_constructor_parameters(self, build: bool) -> None:
        class Service:
            def __init__(self, value: int, *, name: str) -> None:
                self.args = (value, name)

        container = Container()
        container.register(int, lambda: 42)
        container.register(str, lambda: "default")
        container.register(Service, scope="transient")
        if build:
            container.build()

        assert container.resolve(Service).args == (42, "default")
        assert (await container.aresolve(Service)).args == (42, "default")
        assert container.create(Service, name="custom").args == (42, "custom")

    def test_constructor_with_keyword_only_new(self) -> None:
        class Service:
            def __new__(cls, *, value: int) -> Self:
                return super().__new__(cls)

            def __init__(self, value: int) -> None:
                self.value = value

        container = Container()
        container.register(int, lambda: 42)
        container.register(Service)
        assert container.resolve(Service).value == 42

    async def test_nested_resolution_acquires_scope_lock_once(
        self, mocker: MockerFixture
    ) -> None:
        container = Container()

        @container.provider(scope="request")
        async def number() -> int:
            return 42

        @container.provider(scope="request")
        def message(value: int) -> str:
            return str(value)

        async with container.arequest_context() as context:
            lock = context.alock()
            acquire = mocker.spy(type(lock), "acquire")
            assert await container.aresolve(str) == "42"
            assert await container.aresolve(int) == 42
            acquire.assert_called_once_with(lock)

    async def test_concurrent_create_and_resolve_share_dependency(self) -> None:
        class Session:
            pass

        class Service:
            def __init__(self, session: Session) -> None:
                self.session = session

        container = Container()
        closed: list[Session] = []

        @container.provider(scope="request")
        async def session() -> AsyncIterator[Session]:
            await asyncio.sleep(0)
            instance = Session()
            yield instance
            closed.append(instance)

        container.register(Service, scope="request")
        async with container.arequest_context():
            first, second, cached = await asyncio.gather(
                container.acreate(Service),
                container.acreate(Service),
                container.aresolve(Service),
            )
            assert first is not second
            assert first.session is second.session is cached.session
            assert not closed
        assert closed == [cached.session]

    async def test_async_resolution_enters_nested_sync_context_manager(self) -> None:
        class Resource:
            active = False

            def __enter__(self) -> None:
                self.active = True

            def __exit__(self, *exc_info: Any) -> None:
                self.active = False

        container = Container()
        container.register(Resource, scope="request")

        @container.provider(scope="request")
        async def is_active(resource: Resource) -> bool:
            return resource.active

        async with container.arequest_context():
            assert await container.aresolve(bool)
            instance = await container.aresolve(Resource)
            assert instance.active
        assert not instance.active

    def test_scoped_resource_shared_by_alias_and_canonical_type(self) -> None:
        class Base:
            pass

        class Resource(Base):
            pass

        class Service:
            def __init__(self, resource: Resource, alias: Base) -> None:
                self.resource = resource
                self.alias = alias

        container = Container()
        closed: list[Resource] = []

        @container.provider(scope="request")
        def resource() -> Iterator[Resource]:
            instance = Resource()
            yield instance
            closed.append(instance)

        container.alias(Base, Resource)
        container.register(Service, scope="request")
        with container.request_context():
            first = container.resolve(Service)
            assert first.resource is first.alias
        with container.request_context():
            second = container.resolve(Service)
            assert second.resource is second.alias
            assert first.resource is not second.resource
        assert closed == [first.resource, second.resource]

    def test_compile_with_removed_provider(self) -> None:
        class Dependency:
            pass

        class Service:
            def __init__(self, dep: Dependency) -> None:
                self.dep = dep

        container = Container()
        resolver = container._resolver

        container.register(Dependency, scope="singleton")
        service_provider = container.register(Service, scope="singleton")

        resolver.compile(service_provider, is_async=False)

        del container.providers[Dependency]

        resolver.compile(service_provider, is_async=False)

    def test_lazy_compile_with_removed_provider(self) -> None:
        class Dependency:
            pass

        class Service:
            def __init__(self, dep: Dependency) -> None:
                self.dep = dep

        container = Container()
        resolver = container._resolver

        container.register(Dependency, scope="singleton")
        container.register(Service, scope="singleton")

        service_provider = container.providers[Service]

        del container.providers[Dependency]

        resolver.clear_caches()
        resolver.compile(service_provider, is_async=False)

    def test_custom_scope_with_override(self) -> None:
        class Service:
            def __init__(self) -> None:
                self.name = "original"

        container = Container()
        container.register(Service, scope="request")
        resolver = container._resolver

        override_instance = Service()
        override_instance.name = "override"
        token = resolver.add_override(Service, override_instance)

        service_provider = container.providers[Service]
        resolver.compile(service_provider, is_async=False)

        resolver.remove_override(token)

    def test_resolver_override_check_include_not_set(self) -> None:
        """Test override check with include_not_set=True logic."""
        container = Container()
        container.enable_test_mode()

        class Service:
            def __init__(self, val: int) -> None:
                self.val = val

        container.register(int, lambda: 1, scope="transient")
        container.register(Service, scope="transient")

        with container.override(int, 2):
            service = container.resolve(Service)
            assert service.val == 2

    async def test_resolver_async_override(self) -> None:
        """Test async resolution with override."""
        container = Container()
        container.enable_test_mode()
        container.register(int, lambda: 1, scope="singleton")

        with container.override(int, 2):
            val = await container.aresolve(int)
            assert val == 2

    def test_resolver_from_context_with_override(self) -> None:
        """Test from_context provider with override."""
        container = Container()
        container.enable_test_mode()
        container.register(int, scope="request", from_context=True)

        with container.request_context():
            with container.override(int, 100):
                assert container.resolve(int) == 100

    async def test_resolver_async_from_context_with_override(self) -> None:
        """Test async from_context provider with override."""
        container = Container()
        container.enable_test_mode()
        container.register(int, scope="request", from_context=True)

        async with container.arequest_context():
            with container.override(int, 100):
                assert await container.aresolve(int) == 100

    def test_resolver_post_resolve_override_nested(self) -> None:
        """Test nested dependency override patching."""
        container = Container()
        container.enable_test_mode()

        class Config:
            def __init__(self, val: int) -> None:
                self.val = val

        class Service:
            def __init__(self, config: Config) -> None:
                self.config = config

        container.register(int, lambda: 1, scope="singleton")
        container.register(Config, scope="singleton")
        container.register(Service, scope="singleton")

        container.register(str, lambda: "dummy", scope="singleton")

        with container.override(str, "active"):
            # Service created here should support nested overrides
            service = container.resolve(Service)

            mock_config = Config(2)
            with container.override(Config, mock_config):
                assert service.config.val == 2

    def test_resolver_override_not_set(self) -> None:
        """Test _get_override_for when not set."""
        container = Container()
        container.enable_test_mode()
        container.register(int, lambda: 1, scope="singleton")
        container.register(str, lambda: "s", scope="singleton")

        with container.override(str, "test"):
            assert container.resolve(int) == 1

    def test_instance_proxy_dependency_type(self) -> None:
        """Test InstanceProxy.dependency_type property."""
        proxy = InstanceProxy(1, dependency_type=int)
        # Use object.__getattribute__ to bypass proxy delegation
        assert object.__getattribute__(proxy, "_self_dependency_type") is int

    def test_instance_proxy_callable(self) -> None:
        """Test that InstanceProxy properly delegates __call__ to wrapped object."""

        class Callable:
            def __call__(self) -> str:
                return "HELLO"

        proxy = InstanceProxy(Callable(), dependency_type=Callable)
        assert proxy() == "HELLO"  # ty: ignore[not-callable]

    def test_callable_dependency_in_test_mode(self) -> None:
        """Test that callable dependencies work in test mode (override mode)."""

        class Callable:
            def __call__(self) -> str:
                return "HELLO"

        container = Container()

        @container.provider(scope="singleton")
        def provide_callable() -> Callable:
            return Callable()

        @container.provider(scope="singleton")
        def provide_str(c: Callable) -> str:
            return c()

        container.enable_test_mode()

        assert container.resolve(str) == "HELLO"

    def test_resolver_compile_from_context_create_error(self) -> None:
        """Test that calling create() on a from_context provider raises TypeError."""
        container = Container()
        container.register(int, scope="request", from_context=True)

        with pytest.raises(
            TypeError, match="Cannot create instance for from_context provider"
        ):
            container.create(int)

    def test_resolver_post_resolve_override_no_dict(self) -> None:
        """Test _post_resolve_override with an instance that has no __dict__."""
        container = Container()
        resolver = container._resolver
        assert resolver._post_resolve_override(int, 1) == 1

    def test_resolver_post_resolve_override_with_slots(self) -> None:
        """Test _post_resolve_override with an instance that has __slots__."""

        class Slotted:
            __slots__ = ("val",)

            def __init__(self):
                self.val = 1

        container = Container()
        resolver = container._resolver
        instance = Slotted()
        assert resolver._post_resolve_override(Slotted, instance) is instance

    def test_resolver_post_resolve_override_already_patched(self) -> None:
        """Test _post_resolve_override with an already patched instance."""

        class Service:
            pass

        container = Container()
        resolver = container._resolver
        instance = Service()
        instance.__resolver_getter__ = lambda name: None  # type: ignore
        assert resolver._post_resolve_override(Service, instance) is instance

    def test_resolver_post_resolve_override_direct_match(self) -> None:
        """Test _post_resolve_override where dependency_type is in overrides."""
        container = Container()
        resolver = container._resolver
        resolver.add_override(int, 42)
        assert resolver._post_resolve_override(int, 1) == 42

    def test_resolver_wrap_for_override_already_proxy(self) -> None:
        """Test _wrap_for_override with an already InstanceProxy instance."""
        container = Container()
        resolver = container._resolver
        proxy = InstanceProxy(1, dependency_type=int)
        assert resolver._wrap_for_override(int, proxy) is proxy

    def test_resolver_unresolved_parameter_message(self) -> None:
        """Test the unresolved parameter message logic in _compile_resolver."""
        container = Container()

        def my_func(unregistered: int) -> int:
            return unregistered

        provider = Provider(
            dependency_type=Any,
            factory=my_func,
            scope="transient",
            from_context=False,
            parameters=(
                ProviderParameter(
                    dependency_type=int,
                    name="unregistered",
                    default=None,
                    has_default=False,
                    provider=None,
                ),
            ),
            is_class=False,
            is_coroutine=False,
            is_generator=False,
            is_async_generator=False,
            is_async=False,
            is_resource=False,
        )

        compiled = container._resolver.compile(provider, is_async=False)

        with pytest.raises(
            LookupError, match="You are attempting to get the parameter `unregistered`"
        ):
            compiled.resolve(container)

    def test_resolver_compile_fallback_original_provider(self) -> None:
        """Test fallback to original provider in compile()."""
        container = Container()
        resolver = container._resolver

        def my_main_func(i: int) -> str:
            return str(i)

        sub_provider = Provider(
            dependency_type=int,
            factory=lambda: 42,
            scope="singleton",
            from_context=False,
            parameters=(),
            is_class=False,
            is_coroutine=False,
            is_generator=False,
            is_async_generator=False,
            is_async=False,
            is_resource=False,
        )

        main_provider = Provider(
            dependency_type=str,
            factory=my_main_func,
            scope="singleton",
            from_context=False,
            parameters=(
                ProviderParameter(
                    dependency_type=int,
                    name="i",
                    default=None,
                    has_default=False,
                    provider=sub_provider,
                ),
            ),
            is_class=False,
            is_coroutine=False,
            is_generator=False,
            is_async_generator=False,
            is_async=False,
            is_resource=False,
        )

        # Ensure int is NOT in container.providers
        assert int not in container.providers

        resolver.compile(main_provider, is_async=False)
        assert str in resolver._cache

    def test_resolver_get_cached_async_override(self) -> None:
        """Test get_cached with is_async=True and override_mode=True."""
        container = Container()
        container.enable_test_mode()
        resolver = container._resolver
        container.register(int, lambda: 1)

        with container.override(int, 2):
            asyncio.run(container.aresolve(int))
            assert resolver.get_cached(int, is_async=True) is not None

    def test_resolver_is_coroutine_sync_mode_raises(self) -> None:
        """Test that resolving a coroutine provider in sync mode raises TypeError."""
        container = Container()

        @container.provider(scope="singleton")
        async def my_coro() -> int:
            return 42

        with pytest.raises(TypeError, match="cannot be created in synchronous mode"):
            container.resolve(int)

    def test_resolver_is_async_generator_no_context(self) -> None:
        """Test that async generator provider without context raises ValueError."""
        container = Container()

        async def my_agen() -> AsyncIterator[int]:
            yield 42

        provider = Provider(
            dependency_type=str,
            factory=my_agen,
            scope="transient",
            from_context=False,
            parameters=(),
            is_class=False,
            is_coroutine=False,
            is_generator=False,
            is_async_generator=True,
            is_async=True,
            is_resource=True,
        )

        compiled = container._resolver.compile(provider, is_async=True)

        with pytest.raises(ValueError, match="async stack is required"):
            asyncio.run(compiled.create(container))

    def test_resolver_is_generator_no_context(self) -> None:
        """Test that generator provider without context raises ValueError."""
        container = Container()

        def my_gen() -> Iterator[int]:
            yield 42

        provider = Provider(
            dependency_type=int,
            factory=my_gen,
            scope="transient",
            from_context=False,
            parameters=(),
            is_class=False,
            is_coroutine=False,
            is_generator=True,
            is_async_generator=False,
            is_async=False,
            is_resource=True,
        )

        compiled = container._resolver.compile(provider, is_async=False)

        with pytest.raises(ValueError, match="context is required"):
            compiled.create(container)

    def test_resolver_add_remove_override(self) -> None:
        """Test add_override and remove_override directly on resolver."""
        container = Container()

        resolver = container._resolver
        token = resolver.add_override(int, 10)

        assert resolver.override_mode is True
        assert resolver._get_override_for(int) == 10

        resolver.remove_override(token)

        assert resolver.override_mode is False
        assert resolver._get_override_for(int) is anydi._types.NOT_SET

    def test_resolver_override_not_found(self) -> None:
        """Test _get_override_for when type is not in overrides."""
        container = Container()
        resolver = container._resolver
        resolver.add_override(int, 10)
        assert resolver._get_override_for(str) is ANYDI_NOT_SET

    def test_resolver_clear_caches(self) -> None:
        """Test clear_caches on resolver."""
        container = Container()
        resolver = container._resolver
        container.register(int, lambda: 1)
        container.resolve(int)
        assert int in resolver._cache
        resolver.clear_caches()
        assert int not in resolver._cache

    def test_resolver_post_resolve_override_complex(self) -> None:
        """Test complex _post_resolve_override scenario with InstanceProxy."""
        container = Container()
        container.enable_test_mode()

        class Dependency:
            def __init__(self, val: int):
                self.val = val

        class Service:
            def __init__(self, dep: Dependency):
                self.dep = dep

        container.register(int, lambda: 1)
        container.register(Dependency, scope="singleton")
        container.register(Service, scope="singleton")
        container.register(str, lambda: "s")

        with container.override(str, "trigger"):
            service = container.resolve(Service)

            # Test __resolver_getter__
            val = service.__resolver_getter__("dep")  # type: ignore
            assert isinstance(val, Dependency)

            with pytest.raises(LookupError):
                service.__resolver_getter__("nonexistent")  # type: ignore

            # Test dynamic patching behavior
            assert service.dep.val == 1

            with container.override(Dependency, Dependency(2)):
                assert service.dep.val == 2

            # Test already patched class path
            container._resolver._post_resolve_override(Service, service)

    def test_resolver_wrapped_dependency_uses_creation_context(self) -> None:
        """Test that an instance resolves the scoped dependency of its own context."""
        container = Container()
        container.enable_test_mode()

        class Session:
            pass

        class Service:
            def __init__(self, session: Session) -> None:
                self.session = session

        container.register(Session, scope="request")
        container.register(Service, scope="request")

        with container.request_context():
            service = container.resolve(Service)
            own_session = service.session

        with container.request_context():
            assert container.resolve(Session) is not own_session
            assert service.session is own_session

            replacement = Session()

            with container.override(Session, replacement):
                assert service.session is replacement

    def test_resolver_alias_caching(self) -> None:
        """Test that resolving via alias uses the same cache entry."""

        class IService:
            pass

        class ServiceImpl(IService):
            pass

        container = Container()
        container.register(ServiceImpl, scope="singleton")
        container.alias(IService, ServiceImpl)

        # Resolve via concrete type
        instance1 = container.resolve(ServiceImpl)

        # Resolve via alias - should get same instance
        instance2 = container.resolve(IService)

        assert instance1 is instance2

    def test_resolver_compile_with_alias_dependency(self) -> None:
        """Test that compile() correctly resolves alias when looking up dependency."""

        class IRepository:
            pass

        class RepositoryImpl(IRepository):
            pass

        class Service:
            def __init__(self, repo: IRepository) -> None:
                self.repo = repo

        container = Container()
        container.register(RepositoryImpl, scope="singleton")
        container.alias(IRepository, RepositoryImpl)
        container.register(Service, scope="singleton")

        # Service depends on IRepository (alias) - resolver should find RepositoryImpl
        service = container.resolve(Service)
        assert isinstance(service.repo, RepositoryImpl)

    def test_resolver_compile_with_alias_dependency_override(self) -> None:
        """Test that override works when dependency uses alias type."""

        class IRepository:
            def get_data(self) -> str:
                return "base"

        class RepositoryImpl(IRepository):
            def get_data(self) -> str:
                return "impl"

        class MockRepository(IRepository):
            def get_data(self) -> str:
                return "mock"

        class Service:
            def __init__(self, repo: IRepository) -> None:
                self.repo = repo

        container = Container()
        container.enable_test_mode()
        container.register(RepositoryImpl, scope="singleton")
        container.alias(IRepository, RepositoryImpl)
        container.register(Service, scope="singleton")

        # Override canonical type - should affect Service's dependency
        with container.override(RepositoryImpl, MockRepository()):
            service = container.resolve(Service)
            assert service.repo.get_data() == "mock"

    def test_resolver_override_via_alias(self) -> None:
        """Test that override on canonical type works when resolving via alias."""

        class IService:
            def get_value(self) -> int:
                return 0

        class ServiceImpl(IService):
            def get_value(self) -> int:
                return 1

        class MockService(IService):
            def get_value(self) -> int:
                return 999

        container = Container()
        container.enable_test_mode()
        container.register(ServiceImpl, scope="singleton")
        container.alias(IService, ServiceImpl)

        # Override the canonical type
        with container.override(ServiceImpl, MockService()):
            # Resolve via alias should get the override
            result = container.resolve(IService)
            assert result.get_value() == 999

    def test_resolver_override_via_alias_direct(self) -> None:
        """Test that override on alias type also overrides canonical type."""

        class IService:
            def get_value(self) -> int:
                return 0

        class ServiceImpl(IService):
            def get_value(self) -> int:
                return 1

        class MockService(IService):
            def get_value(self) -> int:
                return 999

        container = Container()
        container.enable_test_mode()
        container.register(ServiceImpl, scope="singleton")
        container.alias(IService, ServiceImpl)

        # Override the alias type - should affect both alias and canonical
        with container.override(IService, MockService()):
            # Resolve via alias should get the override
            result = container.resolve(IService)
            assert result.get_value() == 999

            # Resolve via canonical should also get the override
            result2 = container.resolve(ServiceImpl)
            assert result2.get_value() == 999
