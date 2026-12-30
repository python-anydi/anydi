"""Starlette middleware for AnyDI scoped contexts."""

from __future__ import annotations

try:
    import starlette  # noqa: F401
except ImportError:  # pragma: no cover - CI installs it
    message = (
        "This extension needs `starlette`. Install it with `pip install starlette`."
    )
    raise ImportError(message) from None

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

from anydi import Container


class RequestScopedMiddleware:
    """ASGI middleware for managing request-scoped AnyDI context."""

    def __init__(self, app: ASGIApp, container: Container) -> None:
        self.app = app
        self.container = container

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Only handle HTTP requests or WebSocket connections
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        # A mount with the same middleware is still part of this connection.
        previous = scope.get("anydi.container")
        if previous is self.container:
            await self.app(scope, receive, send)
            return

        scope["anydi.container"] = self.container
        try:
            async with self.container.ascoped_context("request", isolated=True) as ctx:
                if scope["type"] == "http":
                    ctx.set(Request, Request(scope, receive=receive, send=send))
                    await self.app(scope, receive, send)
                    return

                websocket = WebSocket(scope, receive=receive, send=send)
                ctx.set(WebSocket, websocket)
                if self.container.has_scope("websocket"):
                    async with self.container.ascoped_context(
                        "websocket", isolated=True
                    ) as connection:
                        connection.set(WebSocket, websocket)
                        await self.app(scope, receive, send)
                else:
                    await self.app(scope, receive, send)
        finally:
            if previous is None:
                scope.pop("anydi.container", None)
            else:
                scope["anydi.container"] = previous
