"""Measure request-scoped injection with a shared ten-object graph."""

from contextlib import ExitStack
from time import perf_counter_ns

import dishka
import httpx
import wireup
from dishka.integrations.fastapi import FromDishka, inject, setup_dishka
from fastapi import Depends, FastAPI
from starlette.types import Message, Receive, Scope, Send
from wireup.integration.fastapi import setup as setup_wireup

from anydi import Container, Inject
from anydi.ext.fastapi import RequestScopedMiddleware, install
from benchmarks.graph import GRAPH, Application, Config, manual_application


async def throughput(app: FastAPI, count: int) -> float:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://bench"
        ) as client,
    ):
        for _ in range(20):
            response = await client.get("/")
            assert response.status_code == 200
            assert response.json() == "hello world"
        start = perf_counter_ns()
        for _ in range(count):
            response = await client.get("/")
            assert response.status_code == 200
        return count * 1e9 / (perf_counter_ns() - start)


async def manual():
    return manual_application().start()


def native_app() -> FastAPI:
    async def config():
        return Config()

    def layer(cls, dependency):
        async def create(parent=Depends(dependency)):
            return cls(parent)

        return create

    dependency = config
    for cls in GRAPH[1:]:
        dependency = layer(cls, dependency)

    app = FastAPI()

    @app.get("/")
    async def native(service=Depends(dependency)):
        return service.start()

    return app


async def comparisons(count: int) -> dict[str, float]:
    app = FastAPI()
    app.get("/")(manual)
    timings = {
        "manual_rps": await throughput(app, count),
        "depends_rps": await throughput(native_app(), count),
    }

    provider = dishka.Provider(scope=dishka.Scope.REQUEST)
    for cls in GRAPH:
        provider.provide(cls)
    container = dishka.make_async_container(provider)
    try:
        app = FastAPI()

        @app.get("/")
        @inject
        async def via_dishka(service: FromDishka[Application]):
            return service.start()

        setup_dishka(container, app)
        timings["dishka_rps"] = await throughput(app, count)
    finally:
        await container.close()

    with ExitStack() as registrations:
        for cls in GRAPH:
            wireup.injectable(cls, lifetime="scoped")
            registrations.callback(delattr, cls, "__wireup_registration__")
        wireup_container = wireup.create_async_container(injectables=list(GRAPH))

    app = FastAPI()

    @app.get("/")
    async def via_wireup(service: wireup.Injected[Application]):
        return service.start()

    setup_wireup(wireup_container, app)
    timings["wireup_rps"] = await throughput(app, count)
    return timings


async def anydi_requests(container: Container, count: int) -> dict[str, float]:
    app = FastAPI()
    app.add_middleware(RequestScopedMiddleware, container=container)

    @app.get("/")
    async def injected(service: Application = Inject()):
        return service.start()

    install(app, container)
    container.build()

    # Time the ASGI middleware and an injected handler without client or routing.
    @container.inject
    async def endpoint(
        scope: Scope, receive: Receive, send: Send, service: Application = Inject()
    ) -> None:
        assert service.start() == "hello world"

    async def receive() -> Message:
        raise AssertionError("Unexpected read")

    async def send(message: Message) -> None:
        raise AssertionError("Unexpected write")

    middleware = RequestScopedMiddleware(endpoint, container)
    for _ in range(20):
        await middleware({"type": "http"}, receive, send)
    start = perf_counter_ns()
    for _ in range(count * 10):
        await middleware({"type": "http"}, receive, send)
    elapsed = (perf_counter_ns() - start) / (count * 10)
    return {"starlette_ns": elapsed, "anydi_rps": await throughput(app, count)}
