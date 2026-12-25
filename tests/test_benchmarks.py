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


class Config:
    __slots__ = ("message",)

    def __init__(self) -> None:
        self.message = "hello world"


class Repository:
    def __init__(self, config: Config) -> None:
        self._config = config

    def read(self) -> str:
        return self._config.message


class Service:
    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    def handle(self) -> str:
        return self._repository.read()


class UseCase:
    def __init__(self, service: Service) -> None:
        self._service = service

    def execute(self) -> str:
        return self._service.handle()


class Controller:
    def __init__(self, use_case: UseCase) -> None:
        self._use_case = use_case

    def run(self) -> str:
        return self._use_case.execute()


class Handler:
    def __init__(self, controller: Controller) -> None:
        self._controller = controller

    def handle(self) -> str:
        return self._controller.run()


class Middleware:
    def __init__(self, handler: Handler) -> None:
        self._handler = handler

    def process(self) -> str:
        return self._handler.handle()


class Gateway:
    def __init__(self, middleware: Middleware) -> None:
        self._middleware = middleware

    def execute(self) -> str:
        return self._middleware.process()


class Facade:
    def __init__(self, gateway: Gateway) -> None:
        self._gateway = gateway

    def run(self) -> str:
        return self._gateway.execute()


class Application:
    def __init__(self, facade: Facade) -> None:
        self._facade = facade

    def start(self) -> str:
        return self._facade.run()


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


def test_benchmark_singleton_cache_hit(
    benchmark: BenchmarkFixture, container_singleton: Container
) -> None:
    instance = container_singleton.resolve(Application)
    assert benchmark(container_singleton.resolve, Application) is instance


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
    for cls in (
        Repository,
        Service,
        UseCase,
        Controller,
        Handler,
        Middleware,
        Gateway,
        Facade,
        Application,
    ):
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
