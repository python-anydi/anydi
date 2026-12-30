import asyncio
from collections.abc import AsyncIterator, Iterator

import pytest
from fastapi import BackgroundTasks, FastAPI
from starlette.responses import StreamingResponse
from starlette.types import Message, Scope

from anydi import Container, Provide
from anydi.ext.fastapi import RequestScopedMiddleware, install


class Session:
    def __init__(self) -> None:
        self.active = True


def streaming_app(container: Container, events: list[str], outcome: str) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestScopedMiddleware, container=container)

    @container.provider(scope="request")
    def session() -> Iterator[Session]:
        value = Session()
        try:
            yield value
        finally:
            value.active = False
            events.append("closed")

    current = container.ref(Session)

    @app.get("/")
    async def stream(tasks: BackgroundTasks, db: Provide[Session]) -> StreamingResponse:
        async def chunks() -> AsyncIterator[bytes]:
            try:
                assert current.active
                assert await container.aresolve(Session) is db
                yield b"first"
                if outcome == "disconnect":
                    await asyncio.Event().wait()
                await asyncio.sleep(0)
                assert db.active
                yield b"second"
            finally:
                events.append("stream ended")

        def sync_task() -> None:
            assert current.active
            assert container.resolve(Session) is db
            events.append("sync")

        async def async_task() -> None:
            await asyncio.sleep(0)
            assert db.active
            assert await container.aresolve(Session) is db
            events.append("async")
            if outcome == "background_error":
                raise ValueError("background failed")

        tasks.add_task(sync_task)
        tasks.add_task(async_task)
        return StreamingResponse(chunks())

    install(app, container)
    container.build()
    return app


@pytest.mark.parametrize("outcome", ["complete", "disconnect", "background_error"])
async def test_stream_and_background_tasks_share_scope(outcome: str) -> None:
    container = Container()
    events: list[str] = []
    first_chunk = asyncio.Event()
    app = streaming_app(container, events, outcome)
    current = container.ref(Session)
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "method": "GET",
        "path": "/",
        "headers": [],
        "query_string": b"",
    }

    async def receive() -> Message:
        await first_chunk.wait()
        if outcome != "disconnect":
            await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            events.append(message["body"].decode() or "body ended")
            first_chunk.set()

    async with container.arequest_context():
        parent = container.resolve(Session)
        async with asyncio.timeout(5):
            if outcome == "background_error":
                with pytest.raises(ValueError, match="background failed"):
                    await app(scope, receive, send)
            else:
                await app(scope, receive, send)
        assert "anydi.container" not in scope
        assert container.resolve(Session) is parent
        assert parent.active
        if outcome == "disconnect":
            body = ["first", "stream ended"]
        else:
            body = ["first", "second", "stream ended", "body ended"]
        assert events == [*body, "sync", "async", "closed"]
    assert not parent.active
    with pytest.raises(LookupError):
        _ = current.active
