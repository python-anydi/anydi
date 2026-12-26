"""Opt-in framework comparison. Run with `make benchmark-frameworks`."""

from collections.abc import Callable, Iterator
from contextlib import ExitStack
from contextvars import Context, ContextVar
from functools import cache
from itertools import pairwise
from typing import Any, cast

import dishka
import fast_depends
import inject
import injector
import kink
import lagom
import pytest
import rodi
from dependency_injector import providers
from pytest_benchmark.fixture import BenchmarkFixture

from anydi import Container
from benchmarks.graph import GRAPH, Application, Config

Result = Application | tuple[Application, Application]
Workload = Callable[[], Result]
Builder = Callable[[str, ExitStack], Workload]


def anydi(scope: str, stack: ExitStack) -> Workload:
    container = Container()
    for cls in GRAPH:
        container.register(cls, scope=scope)
    stack.enter_context(container)
    if scope == "request":

        def request():
            with container.request_context():
                return container.resolve(Application), container.resolve(Application)

        return request
    return lambda: container.resolve(Application)


def dishka_di(scope: str, stack: ExitStack) -> Workload:
    lifetime = dishka.Scope.REQUEST if scope == "request" else dishka.Scope.APP
    provider = dishka.Provider(scope=lifetime)
    for cls in GRAPH:
        provider.provide(cls, cache=scope != "transient")
    container = dishka.make_container(provider)
    stack.callback(container.close)
    if scope == "request":

        def request():
            with container() as child:
                return child.get(Application), child.get(Application)

        return request
    return lambda: container.get(Application)


def dependency_injector(scope: str, stack: ExitStack) -> Workload:
    provider = {
        "singleton": providers.Singleton,
        "transient": providers.Factory,
        "request": providers.ContextLocalSingleton,
    }[scope]
    dependency = provider(Config)
    for cls in GRAPH[1:-1]:
        dependency = provider(cls, dependency)
    root = provider(Application, dependency)
    if scope == "request":
        # A fresh context isolates every provider, including Config.
        def resolve_twice():
            return root(), root()

        return lambda: Context().run(resolve_twice)
    return lambda: root()


def in_request(resolve: Callable[[], Application]) -> Workload:
    """Isolate context-local bindings for two lookups in the same request."""

    def resolve_twice():
        return resolve(), resolve()

    return lambda: Context().run(resolve_twice)


class RequestScope(injector.Scope):
    """Injector custom scope with one set of providers per Python context."""

    def configure(self):
        self.instances = ContextVar[dict]("instances")

    def get(self, key, provider):
        instances = self.instances.get(None)
        if instances is None:
            instances = {}
            self.instances.set(instances)
        if key not in instances:
            instances[key] = injector.InstanceProvider(provider.get(self.injector))
        return instances[key]


def python_injector(scope: str, stack: ExitStack) -> Workload:
    container = injector.Injector()
    lifetime = {
        "singleton": injector.singleton,
        "transient": injector.noscope,
        "request": RequestScope,
    }[scope]
    for cls in GRAPH:
        container.binder.bind(injector.inject(cls), scope=lifetime)

    def resolve():
        return container.get(Application)

    return in_request(resolve) if scope == "request" else resolve


def context_provider(factory: Callable) -> Callable:
    instance = ContextVar("instance")

    def provide():
        value = instance.get(None)
        if value is None:
            value = factory()
            instance.set(value)
        return value

    return provide


def python_inject(scope: str, stack: ExitStack) -> Workload:
    def configure(binder: inject.Binder) -> None:
        def bind(cls, factory):
            if scope == "singleton":
                binder.bind_to_constructor(cls, factory)
            elif scope == "request":
                binder.bind_to_provider(cls, context_provider(factory))
            else:
                binder.bind_to_provider(cls, factory)

        bind(Config, Config)
        for dep, cls in pairwise(GRAPH):
            bind(cls, lambda cls=cls, dep=dep: cls(container.get_instance(dep)))

    container = inject.Injector(configure)

    def resolve():
        return container.get_instance(Application)

    return in_request(resolve) if scope == "request" else resolve


def kink_di(scope: str, stack: ExitStack) -> Workload:
    container = kink.Container()
    bindings = container.factories if scope == "transient" else container
    bindings[Config] = lambda di: Config()
    for dep, cls in pairwise(GRAPH):
        bindings[cls] = lambda di, cls=cls, dep=dep: cls(di[dep])
    if scope == "request":
        # Sequential requests only. Kink's cache belongs to the whole container.
        def request():
            try:
                return container[Application], container[Application]
            finally:
                container.clear_cache()

        return request
    return lambda: container[Application]


def lagom_di(scope: str, stack: ExitStack) -> Workload:
    container = lagom.Container()
    if scope == "singleton":
        for cls in GRAPH:
            container[cls] = lagom.Singleton(cls)
    if scope == "request":
        classes = list(GRAPH)

        def request():
            with container.temporary_singletons(classes) as child:
                return child[Application], child[Application]

        return request
    return lambda: container[Application]


def rodi_di(scope: str, stack: ExitStack) -> Workload:
    container = rodi.Container()
    register = {
        "singleton": container.add_singleton,
        "transient": container.add_transient,
        "request": container.add_scoped,
    }[scope]
    for cls in GRAPH:
        register(cls)
    services = container.build_provider()
    if scope == "request":

        def request():
            with services.create_scope() as child:
                return child.get(Application), child.get(Application)

        return request
    return lambda: services.get(Application)


def fast_depends_di(scope: str, stack: ExitStack) -> Workload:
    def factory(cls: type, dependency: Callable) -> Callable:
        def provide(
            value=fast_depends.Depends(dependency, use_cache=scope == "request"),
        ):
            return cls(value)

        return provide

    root: Callable = Config
    for cls in GRAPH[1:]:
        root = factory(cls, root)

    if scope == "request":

        @fast_depends.inject(cast=False)
        def request(
            first=fast_depends.Depends(root), second=fast_depends.Depends(root)
        ):
            return first, second

        return request

    build = cast(Callable[[], Application], fast_depends.inject(root, cast=False))
    if scope == "singleton":
        # Keep the FastDepends lookup inside the measurement on every invocation.
        cached = cache(lambda: build())
        stack.callback(cached.cache_clear)

        @fast_depends.inject(cast=False)
        def resolve(app=fast_depends.Depends(cached)):
            return app

        return resolve
    return build


def nodes(app: Application) -> Iterator[Any]:
    """Walk the linear graph outside the timed section, down to Config."""
    node: Any = app
    for cls in reversed(GRAPH):
        assert type(node) is cls
        yield node
        if cls is not Config:
            (node,) = vars(node).values()


CONTAINERS = [
    pytest.param(anydi, id="anydi"),
    pytest.param(dependency_injector, id="dependency-injector"),
    pytest.param(dishka_di, id="dishka"),
    pytest.param(fast_depends_di, id="fast-depends"),
    pytest.param(python_inject, id="inject"),
    pytest.param(python_injector, id="injector"),
    pytest.param(kink_di, id="kink"),
    pytest.param(lagom_di, id="lagom"),
    pytest.param(rodi_di, id="rodi"),
]


@pytest.mark.parametrize("build", CONTAINERS)
def test_singleton(benchmark: BenchmarkFixture, build: Builder) -> None:
    with ExitStack() as stack:
        resolve = build("singleton", stack)
        first = resolve()
        assert isinstance(first, Application)
        assert first.start() == "hello world"
        assert benchmark(resolve) is first


@pytest.mark.parametrize("build", CONTAINERS)
def test_transient(benchmark: BenchmarkFixture, build: Builder) -> None:
    with ExitStack() as stack:
        resolve = build("transient", stack)
        first = resolve()
        second = benchmark(resolve)
        assert isinstance(first, Application)
        assert isinstance(second, Application)
        assert second.start() == "hello world"
        for a, b in zip(nodes(first), nodes(second), strict=True):
            assert a is not b


@pytest.mark.parametrize("build", CONTAINERS)
def test_request(benchmark: BenchmarkFixture, build: Builder) -> None:
    with ExitStack() as stack:
        request = build("request", stack)
        first = request()
        second = benchmark(request)
        assert isinstance(first, tuple)
        assert isinstance(second, tuple)
        assert first[0] is first[1]
        assert second[0] is second[1]
        assert second[0].start() == "hello world"
        for a, b in zip(nodes(first[0]), nodes(second[0]), strict=True):
            assert a is not b
