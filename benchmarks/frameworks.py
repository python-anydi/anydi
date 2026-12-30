"""Opt-in framework comparison. Run with `make benchmark-frameworks`."""

from collections.abc import Callable, Iterator
from contextlib import ExitStack
from contextvars import Context, ContextVar
from functools import cache
from itertools import pairwise
from typing import Any, Literal, cast
from unittest.mock import patch

import dishka
import fast_depends
import inject
import injector
import kink
import lagom
import pytest
import rodi
import wireup
from dependency_injector import providers
from pytest_benchmark.fixture import BenchmarkFixture

from anydi import Container
from benchmarks.graph import GRAPH, Application, Config

Workload = Callable[[], object]
Graph = tuple[type, ...]
Builder = Callable[[str, ExitStack, Graph], Workload]


def anydi(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    root = graph[-1]
    container = Container()
    for cls in graph:
        container.register(cls, scope=scope)
    stack.enter_context(container)
    if scope == "request":

        def request():
            with container.request_context():
                return container.resolve(root), container.resolve(root)

        return request
    return lambda: container.resolve(root)


def dishka_di(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    root = graph[-1]
    lifetime = dishka.Scope.REQUEST if scope == "request" else dishka.Scope.APP
    provider = dishka.Provider(scope=lifetime)
    for cls in graph:
        provider.provide(cls, cache=scope != "transient")
    container = dishka.make_container(provider)
    stack.callback(container.close)
    if scope == "request":

        def request():
            with container() as child:
                return child.get(root), child.get(root)

        return request
    return lambda: container.get(root)


def dependency_injector(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    provider = {
        "singleton": providers.Singleton,
        "transient": providers.Factory,
        "request": providers.ContextLocalSingleton,
    }[scope]
    root = provider(Config)
    for cls in graph[1:]:
        root = provider(cls, root)
    return in_request(root) if scope == "request" else lambda: root()


def in_request(resolve: Workload) -> Workload:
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


def python_injector(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    root = graph[-1]
    container = injector.Injector()
    lifetime = {
        "singleton": injector.singleton,
        "transient": injector.noscope,
        "request": RequestScope,
    }[scope]
    for cls in graph:
        # Injector annotates __init__ in place. Restore it for the next library.
        stack.enter_context(patch.dict(vars(cls.__init__)))
        container.binder.bind(injector.inject(cls), scope=lifetime)

    def resolve():
        return container.get(root)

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


def python_inject(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    root = graph[-1]

    def configure(binder: inject.Binder) -> None:
        def bind(cls, factory):
            if scope == "singleton":
                binder.bind_to_constructor(cls, factory)
            elif scope == "request":
                binder.bind_to_provider(cls, context_provider(factory))
            else:
                binder.bind_to_provider(cls, factory)

        bind(Config, Config)
        for dep, cls in pairwise(graph):
            bind(cls, lambda cls=cls, dep=dep: cls(container.get_instance(dep)))

    container = inject.Injector(configure)

    def resolve():
        return container.get_instance(root)

    return in_request(resolve) if scope == "request" else resolve


def kink_di(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    root = graph[-1]
    container = kink.Container()
    bindings = container.factories if scope == "transient" else container
    bindings[Config] = lambda di: Config()
    for dep, cls in pairwise(graph):
        bindings[cls] = lambda di, cls=cls, dep=dep: cls(di[dep])
    if scope == "request":
        # Sequential requests only. Kink's cache belongs to the whole container.
        def request():
            try:
                return container[root], container[root]
            finally:
                container.clear_cache()

        return request
    return lambda: container[root]


def lagom_di(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    root = graph[-1]
    container = lagom.Container()
    if scope == "singleton":
        for cls in graph:
            container[cls] = lagom.Singleton(cls)
    if scope == "request":
        classes = list(graph)

        def request():
            with container.temporary_singletons(classes) as child:
                return child[root], child[root]

        return request
    return lambda: container[root]


def rodi_di(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    root = graph[-1]
    container = rodi.Container()
    register = {
        "singleton": container.add_singleton,
        "transient": container.add_transient,
        "request": container.add_scoped,
    }[scope]
    for cls in graph:
        register(cls)
    services = container.build_provider()
    if scope == "request":

        def request():
            with services.create_scope() as child:
                return child.get(root), child.get(root)

        return request
    return lambda: services.get(root)


def fast_depends_di(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    def factory(cls: type, dependency: Callable) -> Callable:
        def provide(
            value=fast_depends.Depends(dependency, use_cache=scope == "request"),
        ):
            return cls(value)

        return provide

    root: Callable = Config
    for cls in graph[1:]:
        root = factory(cls, root)

    if scope == "request":

        @fast_depends.inject(cast=False)
        def request(
            first=fast_depends.Depends(root), second=fast_depends.Depends(root)
        ):
            return first, second

        return request

    build = cast(Workload, fast_depends.inject(root, cast=False))
    if scope == "singleton":
        # Keep the FastDepends lookup inside the measurement on every invocation.
        cached = cache(lambda: build())
        stack.callback(cached.cache_clear)

        @fast_depends.inject(cast=False)
        def resolve(app=fast_depends.Depends(cached)):
            return app

        return resolve
    return build


def wireup_di(scope: str, stack: ExitStack, graph: Graph) -> Workload:
    root = graph[-1]
    lifetime: Literal["singleton", "transient", "scoped"] = "singleton"
    if scope == "request":
        lifetime = "scoped"
    elif scope == "transient":
        lifetime = "transient"

    # Wireup decorates classes in place. Scaling reuses them at several depths.
    with ExitStack() as registrations:
        for cls in graph:
            wireup.injectable(cls, lifetime=lifetime)
            registrations.callback(delattr, cls, "__wireup_registration__")
        container = wireup.create_sync_container(injectables=list(graph))
    stack.callback(container.close)
    if scope == "request":

        def request():
            with container.enter_scope() as child:
                return child.get(root), child.get(root)

        return request
    if scope == "transient":
        child = stack.enter_context(container.enter_scope())
        return lambda: child.get(root)
    return lambda: container.get(root)


def nodes(app: Application) -> Iterator[Any]:
    """Walk the linear graph outside the timed section, down to Config."""
    node: Any = app
    for cls in reversed(GRAPH):
        assert type(node) is cls
        yield node
        if cls is not Config:
            (node,) = vars(node).values()


BUILDERS: dict[str, Builder] = {
    "anydi": anydi,
    "dependency-injector": dependency_injector,
    "dishka": dishka_di,
    "fast-depends": fast_depends_di,
    "inject": python_inject,
    "injector": python_injector,
    "kink": kink_di,
    "lagom": lagom_di,
    "rodi": rodi_di,
    "wireup": wireup_di,
}
CONTAINERS = [pytest.param(build, id=name) for name, build in BUILDERS.items()]


@pytest.mark.parametrize("build", CONTAINERS)
def test_singleton(benchmark: BenchmarkFixture, build: Builder) -> None:
    with ExitStack() as stack:
        resolve = build("singleton", stack, GRAPH)
        first = resolve()
        assert isinstance(first, Application)
        assert first.start() == "hello world"
        assert benchmark(resolve) is first


@pytest.mark.parametrize("build", CONTAINERS)
def test_transient(benchmark: BenchmarkFixture, build: Builder) -> None:
    with ExitStack() as stack:
        resolve = build("transient", stack, GRAPH)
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
        request = build("request", stack, GRAPH)
        first = request()
        second = benchmark(request)
        assert isinstance(first, tuple)
        assert isinstance(second, tuple)
        assert first[0] is first[1]
        assert second[0] is second[1]
        assert second[0].start() == "hello world"
        for a, b in zip(nodes(first[0]), nodes(second[0]), strict=True):
            assert a is not b
