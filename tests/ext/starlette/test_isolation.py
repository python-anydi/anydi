import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest
from starlette.requests import ClientDisconnect, Request
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send
from starlette.websockets import WebSocket

from anydi import Container
from anydi.ext.starlette.middleware import RequestScopedMiddleware


class Session: ...


class Connection: ...


async def test_overlapping_requests_restore_parent_context() -> None:
    container = Container()
    container.register(Request, scope="request", from_context=True)
    closed: list[Session] = []
    seen: list[Session] = []
    both_started = asyncio.Barrier(2)

    @container.provider(scope="request")
    async def session() -> AsyncIterator[Session]:
        value = Session()
        try:
            yield value
        finally:
            closed.append(value)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        value = await container.aresolve(Session)
        seen.append(value)
        await asyncio.wait_for(both_started.wait(), timeout=5)
        assert await container.aresolve(Session) is value
        assert (await container.aresolve(Request)).scope is scope

    middleware = RequestScopedMiddleware(app, container)
    async with container.arequest_context() as context:
        parent = Request({"type": "http"})
        context.set(Request, parent)
        outer = await container.aresolve(Session)
        await asyncio.gather(
            middleware({"type": "http"}, AsyncMock(), AsyncMock()),
            middleware({"type": "http"}, AsyncMock(), AsyncMock()),
        )
        assert len(set(seen)) == 2
        assert outer not in seen
        assert set(closed) == set(seen)
        assert await container.aresolve(Request) is parent
        assert await container.aresolve(Session) is outer
    assert closed[-1] is outer
    assert len(closed) == 3


@pytest.mark.parametrize("cancel", [True, False])
async def test_websocket_cleanup_and_parent_restoration(cancel: bool) -> None:
    container = Container()
    container.register_scope("websocket", parents=["request"])
    container.register(WebSocket, scope="websocket", from_context=True)
    closed: list[object] = []
    started = asyncio.Event()
    seen: list[object] = []

    @container.provider(scope="request")
    async def session() -> AsyncIterator[Session]:
        value = Session()
        try:
            yield value
        finally:
            closed.append(value)

    @container.provider(scope="websocket")
    async def connection(session: Session) -> AsyncIterator[Connection]:
        value = Connection()
        try:
            yield value
        finally:
            await asyncio.sleep(0)
            closed.append(value)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        seen.extend(
            [
                await container.aresolve(Session),
                await container.aresolve(Connection),
            ]
        )
        started.set()
        if cancel:
            await asyncio.Event().wait()
        raise ValueError("handler failed")

    middleware = RequestScopedMiddleware(app, container)
    async with (
        container.arequest_context(),
        container.ascoped_context("websocket") as context,
    ):
        parent = WebSocket({"type": "websocket"}, AsyncMock(), AsyncMock())
        context.set(WebSocket, parent)
        outer = await container.aresolve(Connection)
        outer_session = await container.aresolve(Session)
        scope: Scope = {"type": "websocket"}
        if cancel:
            task = asyncio.create_task(middleware(scope, AsyncMock(), AsyncMock()))
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(ValueError, match="handler failed"):
                await middleware(scope, AsyncMock(), AsyncMock())
        assert outer not in seen
        assert outer_session not in seen
        assert "anydi.container" not in scope
        assert closed == seen[::-1]
        assert await container.aresolve(WebSocket) is parent
        assert await container.aresolve(Connection) is outer
    assert closed == [*seen[::-1], outer, outer_session]


async def test_nested_http_error_restores_outer_container() -> None:
    outer = Container()
    inner = Container()
    closed: list[Session] = []

    @inner.provider(scope="request")
    async def session() -> AsyncIterator[Session]:
        value = Session()
        try:
            yield value
        finally:
            closed.append(value)

    async def fail(scope: Scope, receive: Receive, send: Send) -> None:
        assert scope["anydi.container"] is inner
        await inner.aresolve(Session)
        raise ValueError("handler failed")

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        with pytest.raises(ValueError, match="handler failed"):
            await RequestScopedMiddleware(fail, inner)(scope, receive, send)
        assert scope["anydi.container"] is outer
        assert len(closed) == 1

    scope: Scope = {"type": "http"}
    await RequestScopedMiddleware(app, outer)(scope, AsyncMock(), AsyncMock())
    assert "anydi.container" not in scope


async def test_failed_stream_send_closes_request() -> None:
    container = Container()
    events: list[str] = []

    @container.provider(scope="request")
    async def session() -> AsyncIterator[Session]:
        try:
            yield Session()
        finally:
            await asyncio.sleep(0)
            events.append("closed")

    async def chunks() -> AsyncIterator[bytes]:
        await container.aresolve(Session)
        yield b"chunk"

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            events.append("send")
            raise BrokenPipeError("client disconnected")

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("Unexpected receive")

    scope: Scope = {
        "type": "http",
        "method": "GET",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
    }
    app = RequestScopedMiddleware(StreamingResponse(chunks()), container)
    async with asyncio.timeout(5):
        try:
            await app(scope, receive, send)
        except* (BrokenPipeError, ClientDisconnect):
            # Starlette versions differ in how they report a failed send.
            events.append("disconnected")
    assert events == ["send", "closed", "disconnected"]
    assert "anydi.container" not in scope
    with pytest.raises(LookupError):
        await container.aresolve(Session)
