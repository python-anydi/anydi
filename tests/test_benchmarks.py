import asyncio
import contextlib
import sys
from collections.abc import Generator, Iterator

import anyio
import pytest
from pytest_codspeed import BenchmarkFixture

if "--codspeed" not in sys.argv:
    raise pytest.skip.Exception(
        "Benchmark tests are skipped by default; run with --codspeed.",
        allow_module_level=True,
    )

from anydi import (
    Container,
    Inject,
    global_ref,
    reset_global_container,
    set_global_container,
)
from benchmarks.generics import SQLStore, Store, generic_pair
from benchmarks.graph import (
    GRAPH,
    Application,
    Config,
    Controller,
    Facade,
    Gateway,
    Handler,
    Middleware,
    Repository,
    Service,
    UseCase,
    provider_tree,
)


@contextlib.contextmanager
def _global_container(container: Container) -> Generator[Container, None, None]:
    """Make the container global for the duration of a benchmark."""
    reset_global_container()
    set_global_container(container)
    try:
        yield container
    finally:
        reset_global_container()


@pytest.fixture
def container_singleton():  # noqa: C901
    container = Container()

    @container.provider(scope="singleton")
    def provide_config() -> Config:
        return Config()

    @container.provider(scope="singleton")
    def provide_repository(config: Config) -> Repository:
        return Repository(config)

    @container.provider(scope="singleton")
    def provide_service(repository: Repository) -> Service:
        return Service(repository)

    @container.provider(scope="singleton")
    def provide_use_case(service: Service) -> UseCase:
        return UseCase(service)

    @container.provider(scope="singleton")
    def provide_controller(use_case: UseCase) -> Controller:
        return Controller(use_case)

    @container.provider(scope="singleton")
    def provide_handler(controller: Controller) -> Handler:
        return Handler(controller)

    @container.provider(scope="singleton")
    def provide_middleware(handler: Handler) -> Middleware:
        return Middleware(handler)

    @container.provider(scope="singleton")
    def provide_gateway(middleware: Middleware) -> Gateway:
        return Gateway(middleware)

    @container.provider(scope="singleton")
    def provide_facade(gateway: Gateway) -> Facade:
        return Facade(gateway)

    @container.provider(scope="singleton")
    def provide_application(facade: Facade) -> Application:
        return Application(facade)

    container.start()
    yield container
    container.close()


@pytest.fixture
def container_transient():  # noqa: C901
    container = Container()

    @container.provider(scope="transient")
    def provide_config() -> Config:
        return Config()

    @container.provider(scope="transient")
    def provide_repository(config: Config) -> Repository:
        return Repository(config)

    @container.provider(scope="transient")
    def provide_service(repository: Repository) -> Service:
        return Service(repository)

    @container.provider(scope="transient")
    def provide_use_case(service: Service) -> UseCase:
        return UseCase(service)

    @container.provider(scope="transient")
    def provide_controller(use_case: UseCase) -> Controller:
        return Controller(use_case)

    @container.provider(scope="transient")
    def provide_handler(controller: Controller) -> Handler:
        return Handler(controller)

    @container.provider(scope="transient")
    def provide_middleware(handler: Handler) -> Middleware:
        return Middleware(handler)

    @container.provider(scope="transient")
    def provide_gateway(middleware: Middleware) -> Gateway:
        return Gateway(middleware)

    @container.provider(scope="transient")
    def provide_facade(gateway: Gateway) -> Facade:
        return Facade(gateway)

    @container.provider(scope="transient")
    def provide_application(facade: Facade) -> Application:
        return Application(facade)

    return container


@pytest.fixture
def container_request():  # noqa: C901
    container = Container()

    @container.provider(scope="request")
    def provide_config() -> Config:
        return Config()

    @container.provider(scope="request")
    def provide_repository(config: Config) -> Repository:
        return Repository(config)

    @container.provider(scope="request")
    def provide_service(repository: Repository) -> Service:
        return Service(repository)

    @container.provider(scope="request")
    def provide_use_case(service: Service) -> UseCase:
        return UseCase(service)

    @container.provider(scope="request")
    def provide_controller(use_case: UseCase) -> Controller:
        return Controller(use_case)

    @container.provider(scope="request")
    def provide_handler(controller: Controller) -> Handler:
        return Handler(controller)

    @container.provider(scope="request")
    def provide_middleware(handler: Handler) -> Middleware:
        return Middleware(handler)

    @container.provider(scope="request")
    def provide_gateway(middleware: Middleware) -> Gateway:
        return Gateway(middleware)

    @container.provider(scope="request")
    def provide_facade(gateway: Gateway) -> Facade:
        return Facade(gateway)

    @container.provider(scope="request")
    def provide_application(facade: Facade) -> Application:
        return Application(facade)

    return container


def test_benchmark_singleton_scope(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    """Benchmark singleton scope resolution."""

    def resolve() -> str:
        return container_singleton.resolve(Application).start()

    result = benchmark(resolve)
    assert result == "hello world"


def test_benchmark_singleton_cache_hit_batch(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    instance = container_singleton.resolve(Application)
    resolve = container_singleton.resolve

    def resolve_batch() -> Application:
        result = instance
        for _ in range(1000):
            result = resolve(Application)
        return result

    assert benchmark(resolve_batch) is instance


def test_benchmark_register_generic_aliases(benchmark: BenchmarkFixture) -> None:
    pairs = [generic_pair() for _ in range(250)]

    def register() -> Container:
        c = Container()
        for port, adapter in pairs:
            c.register(adapter, alias=port)
        return c

    assert len(benchmark(register).aliases) == len(pairs)


def test_benchmark_first_generic_alias(benchmark: BenchmarkFixture) -> None:
    def setup():
        c = Container()
        c.register(SQLStore, alias=Store)
        c.build()
        return (c, Store[Config]), {}

    assert isinstance(benchmark.pedantic(Container.resolve, setup=setup), SQLStore)


def test_benchmark_generic_alias_cache_hit_batch(benchmark: BenchmarkFixture) -> None:
    c = Container()
    c.register(SQLStore, alias=Store)
    c.build()
    key = Store[Config]
    instance = c.resolve(SQLStore[Config])
    resolve = c.resolve

    def resolve_batch() -> Store[Config]:
        result = instance
        for _ in range(1_000):
            result = resolve(key)
        return result

    assert benchmark(resolve_batch) is instance


def test_benchmark_singleton_cache_hit_async(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    instance = container_singleton.resolve(Application)

    async def resolve_batch() -> Application:
        result = instance
        for _ in range(1000):
            result = await container_singleton.aresolve(Application)
        return result

    assert benchmark(anyio.run, resolve_batch) is instance


def test_benchmark_transient_scope(
    benchmark: BenchmarkFixture, container_transient: Container
) -> None:
    """Benchmark transient scope resolution."""

    def resolve() -> str:
        return container_transient.resolve(Application).start()

    result = benchmark(resolve)
    assert result == "hello world"


@pytest.mark.parametrize("config_scope", ["transient", "singleton"])
def test_benchmark_transient_classes(
    benchmark: BenchmarkFixture, config_scope: str
) -> None:
    container = Container()
    container.register(Config, scope=config_scope)
    for cls in GRAPH[1:]:
        container.register(cls, scope="transient")

    def resolve() -> str:
        return container.resolve(Application).start()

    result = benchmark(resolve)
    assert result == "hello world"


@pytest.mark.parametrize("resource_count", [0, 25])
def test_benchmark_request_context(
    benchmark: BenchmarkFixture, resource_count: int
) -> None:
    container = Container()

    def resource() -> Iterator[object]:
        yield object()

    for idx in range(resource_count):
        container.register(type(f"Resource{idx}", (), {}), resource, scope="request")

    def enter_and_exit() -> None:
        with container.request_context():
            pass

    benchmark(enter_and_exit)


def test_benchmark_request_scope(
    benchmark: BenchmarkFixture, container_request: Container
) -> None:
    """Benchmark request scope resolution."""

    def resolve() -> str:
        with container_request.request_context():
            return container_request.resolve(Application).start()

    result = benchmark(resolve)
    assert result == "hello world"


def test_benchmark_singleton_scope_async(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    """Benchmark singleton scope async resolution."""

    async def resolve() -> str:
        return (await container_singleton.aresolve(Application)).start()

    result = benchmark(lambda: anyio.run(resolve))
    assert result == "hello world"


def test_benchmark_transient_scope_async(
    benchmark: BenchmarkFixture, container_transient: Container
) -> None:
    """Benchmark transient scope async resolution."""

    async def resolve() -> str:
        return (await container_transient.aresolve(Application)).start()

    result = benchmark(lambda: anyio.run(resolve))
    assert result == "hello world"


def test_benchmark_request_scope_async(
    benchmark: BenchmarkFixture, container_request: Container
) -> None:
    """Benchmark request scope async resolution."""

    async def resolve() -> str:
        async with container_request.arequest_context():
            return (await container_request.aresolve(Application)).start()

    result = benchmark(lambda: anyio.run(resolve))
    assert result == "hello world"


def test_benchmark_transient_batch_async(
    benchmark: BenchmarkFixture, container_transient: Container
) -> None:

    async def resolve_batch() -> str:
        for _ in range(100):
            result = (await container_transient.aresolve(Application)).start()
        return result

    result = benchmark(anyio.run, resolve_batch)
    assert result == "hello world"


def test_benchmark_request_batch_async(
    benchmark: BenchmarkFixture, container_request: Container
) -> None:

    async def resolve_batch() -> str:
        for _ in range(100):
            async with container_request.arequest_context():
                result = (await container_request.aresolve(Application)).start()
        return result

    result = benchmark(anyio.run, resolve_batch)
    assert result == "hello world"


def test_benchmark_mixed_request_batch_async(
    benchmark: BenchmarkFixture, container_request: Container
) -> None:
    """An async entry point with a synchronous ten-level request graph."""

    @container_request.provider(scope="request")
    async def endpoint(app: Application) -> str:
        return app.start()

    async def resolve_batch() -> str:
        for _ in range(100):
            async with container_request.arequest_context():
                result = await container_request.aresolve(str)
        return result

    assert benchmark(anyio.run, resolve_batch) == "hello world"


def test_benchmark_inject_singleton(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    """Benchmark function injection with singleton scope."""

    @container_singleton.inject
    def process(app: Application = Inject()) -> str:
        return app.start()

    result = benchmark(process)
    assert result == "hello world"


def test_benchmark_inject_transient(
    benchmark: BenchmarkFixture, container_transient: Container
) -> None:
    """Benchmark function injection with transient scope."""

    @container_transient.inject
    def process(app: Application = Inject()) -> str:
        return app.start()

    result = benchmark(process)
    assert result == "hello world"


def test_benchmark_inject_request(
    benchmark: BenchmarkFixture, container_request: Container
) -> None:
    """Benchmark function injection with request scope."""

    @container_request.inject
    def process(app: Application = Inject()) -> str:
        return app.start()

    with container_request.request_context():
        result = benchmark(process)
        assert result == "hello world"


def test_benchmark_ref_singleton(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    """Benchmark lazy reference access with singleton scope."""
    app = container_singleton.ref(Application)

    def process() -> str:
        return app.start()

    result = benchmark(process)
    assert result == "hello world"


def test_benchmark_ref_singleton_without_cache(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    """Benchmark lazy reference access resolving on every access."""
    app = container_singleton.ref(Application, cache=False)

    def process() -> str:
        return app.start()

    result = benchmark(process)
    assert result == "hello world"


def test_benchmark_ref_request(
    benchmark: BenchmarkFixture, container_request: Container
) -> None:
    """Benchmark lazy reference access with request scope."""
    app = container_request.ref(Application)

    def process() -> str:
        return app.start()

    with container_request.request_context():
        result = benchmark(process)
        assert result == "hello world"


def test_benchmark_global_ref_singleton(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    """Benchmark global reference access with singleton scope."""
    with _global_container(container_singleton):
        app = global_ref(Application)

        def process() -> str:
            return app.start()

        result = benchmark(process)
        assert result == "hello world"


def test_benchmark_global_ref_request(
    benchmark: BenchmarkFixture, container_request: Container
) -> None:
    """Benchmark global reference access with request scope."""
    with _global_container(container_request):
        app = global_ref(Application)

        def process() -> str:
            return app.start()

        with container_request.request_context():
            result = benchmark(process)
            assert result == "hello world"


def test_benchmark_inject_singleton_async(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    """Benchmark async function injection with singleton scope."""

    @container_singleton.inject
    async def process(app: Application = Inject()) -> str:
        return app.start()

    result = benchmark(lambda: anyio.run(process))
    assert result == "hello world"


def test_benchmark_inject_transient_async(
    benchmark: BenchmarkFixture, container_transient: Container
) -> None:
    """Benchmark async function injection with transient scope."""

    @container_transient.inject
    async def process(app: Application = Inject()) -> str:
        return app.start()

    result = benchmark(lambda: anyio.run(process))
    assert result == "hello world"


def test_benchmark_inject_request_async(
    benchmark: BenchmarkFixture, container_request: Container
) -> None:
    """Benchmark async function injection with request scope."""

    @container_request.inject
    async def process(app: Application = Inject()) -> str:
        return app.start()

    async def run_in_context() -> str:
        async with container_request.arequest_context():
            return await process()

    result = benchmark(lambda: anyio.run(run_in_context))
    assert result == "hello world"


def test_benchmark_first_resolution(benchmark: BenchmarkFixture) -> None:
    from anydi._resolver import _compile_source

    def setup():
        container = Container()
        for cls in GRAPH:
            container.register(cls)
        container.build()
        # Earlier benchmarks in this process may have compiled the same graph.
        _compile_source.cache_clear()
        return (container, Application), {}

    app = benchmark.pedantic(Container.resolve, setup=setup)
    assert app.start() == "hello world"


def test_benchmark_build(benchmark: BenchmarkFixture) -> None:
    graph = provider_tree(1_000)

    def setup():
        container = Container()
        for cls in graph:
            container.register(cls)
        return (container,), {}

    benchmark.pedantic(Container.build, setup=setup)


@pytest.mark.parametrize("valid", [True, False], ids=["valid", "missing"])
def test_benchmark_check(benchmark: BenchmarkFixture, valid: bool) -> None:
    graph = provider_tree(1_000)
    container = Container()
    for cls in graph if valid else graph[1:]:
        container.register(cls)
    diagnostics = benchmark(container.check)
    if valid:
        assert diagnostics == ()
    else:
        assert len(diagnostics) == 2
        assert all(error.code == "MISSING_DEPENDENCY" for error in diagnostics)
    assert not container.ready


def test_benchmark_warm_http_request_scope(benchmark: BenchmarkFixture) -> None:
    from starlette.types import Message, Receive, Scope, Send

    from anydi.ext.starlette.middleware import RequestScopedMiddleware

    container = Container()
    for cls in GRAPH:
        container.register(cls, scope="request")
    container.build()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await container.aresolve(Application)

    async def receive() -> Message:
        raise AssertionError("Unexpected read")

    async def send(message: Message) -> None:
        raise AssertionError("Unexpected write")

    middleware = RequestScopedMiddleware(app, container)

    async def run_batch() -> None:
        for _ in range(100):
            await middleware({"type": "http"}, receive, send)

    with asyncio.Runner() as runner:
        # Compile resolvers and start the worker before measuring request scopes.
        runner.run(run_batch())

        def measure_batch() -> None:
            runner.run(run_batch())

        benchmark(measure_batch)
