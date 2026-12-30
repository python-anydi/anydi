# FastAPI extension

`FastAPI` has a dependency injection of its own, so `AnyDI` slots into it: use the `Provide` annotation or the `Inject` marker in place of `Depends`.


```python
from typing import Annotated

from fastapi import FastAPI, Path

import anydi.ext.fastapi
from anydi import Container, Provide


class HelloService:
    async def say_hello(self, name: str) -> str:
        return f"Hello, {name}"


container = Container()
container.register(HelloService)

app = FastAPI()


@app.get("/hello/{name}")
async def say_hello(
    name: Annotated[str, Path()],
    hello_service: Provide[HelloService],
) -> str:
    return await hello_service.say_hello(name=name)


anydi.ext.fastapi.install(app, container)
```

!!! note

    To detect a dependency type, provide a valid type annotation.

    `Provide[Service]` is equivalent to `Annotated[Service, Inject()]`.

You can also use `Inject()` marker:

```python
@app.get("/hello/{name}")
async def say_hello(
    name: str = Path(),
    hello_service: HelloService = Inject(),
) -> str:
    return await hello_service.say_hello(name=name)
```


`install()` validates existing routes and checks new routes as you add them.

`Provide` and `Inject()` look up the container on the event loop. You can
still call `anydi.ext.fastapi.get_container(connection)` synchronously.
If you set `app.dependency_overrides[get_container]` in a test, injected
parameters and explicit `Depends(get_container)` dependencies use the same
override. FastAPI still runs synchronous overrides in its thread pool.


## Mounted applications

`install` walks the applications mounted under the one it is given, so the routes of a sub-application resolve from the same container. Add the `RequestScopedMiddleware` to the outer application:

```python
from fastapi import FastAPI
from starlette.middleware import Middleware

import anydi.ext.fastapi
from anydi import Container, Provide
from anydi.ext.fastapi import RequestScopedMiddleware

container = Container()
container.register(HelloService)

admin = FastAPI()


@admin.get("/hello")
async def say_hello(hello_service: Provide[HelloService]) -> str:
    return await hello_service.say_hello(name="admin")


app = FastAPI(middleware=[Middleware(RequestScopedMiddleware, container=container)])
app.mount("/admin", admin)

anydi.ext.fastapi.install(app, container)
```

If you install a separate container on a sub-application, call `install()`
on the child before mounting it. The child validates its routes against
its own container. Add `RequestScopedMiddleware` on the child as well if
it needs scoped dependencies from that container. When both middleware
instances use the same container, they share one scope for the connection.


## Lifespan support

If you need to use `AnyDI` resources in your `FastAPI` application, you can add `AnyDI` startup and shutdown events to the `FastAPI` lifecycle events.

You can do this like this:

```python
from fastapi import FastAPI

from anydi import Container

container = Container()

app = FastAPI(on_startup=[container.astart], on_shutdown=[container.aclose])
```

or using lifespan handler:

```python
import contextlib
from typing import AsyncIterator

from fastapi import FastAPI

from anydi import Container

container = Container()


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await container.astart()
    yield
    await container.aclose()


app = FastAPI(lifespan=lifespan)
```


## Request scope

To use `request`-scoped dependencies in your `FastAPI` application, use the `RequestScopedMiddleware`. This middleware creates dependencies that are tied to each request lifecycle. You can also access the `Request` object.

Here is an example:

```python
from dataclasses import dataclass

from fastapi import FastAPI, Path, Request
from starlette.middleware import Middleware

import anydi.ext.fastapi
from anydi import Container, Provide
from anydi.ext.fastapi import RequestScopedMiddleware


@dataclass
class User:
    id: str
    email: str


class UserService:
    def __init__(self, request: Request) -> None:
        self.request = request

    async def get_user(self, user_id: str) -> User:
        # Use request headers, IP, etc., from the Request object as needed
        client_ip = self.request.client.host
        return User(id=user_id, email=f"user-{client_ip}@mail.com")


container = Container()
# The middleware puts the request into the scoped context, and this is what
# lets a provider take it as a parameter.
container.register(Request, scope="request", from_context=True)


@container.provider(scope="request")
def user_service(request: Request) -> UserService:
    return UserService(request=request)


app = FastAPI(
    middleware=[
        Middleware(RequestScopedMiddleware, container=container),
    ],
)


@app.get("/user/{user_id}")
async def get_user(
    user_id: str,
    user_service: Provide[UserService],
) -> dict:
    user = await user_service.get_user(user_id=user_id)
    return {"id": user.id, "email": user.email}


# Install `AnyDI` support in FastAPI
anydi.ext.fastapi.install(app, container)
```

The middleware puts the `Request` into the request context for the length
of the call. Register it with `from_context=True` so providers can take it
as a parameter.

In `FastAPI` and `Starlette`, each HTTP request and WebSocket connection
gets a fresh request scope even if the caller already has an active one.
The middleware restores the caller's context when the application returns,
raises or gets cancelled. For a WebSocket it closes the connection scope
before the request scope. See [resource cleanup](../usage/providers/resources.md)
for handling cancellation in asynchronous providers.

### Streaming and background tasks

The request scope stays open while a `StreamingResponse` produces its
body and while the response awaits its `BackgroundTasks`. Both sync and
async callbacks can access the same request-scoped instance as the route.
If a client disconnects, the middleware closes the scope when the
application finishes handling the disconnect. A background callback can
fail or never run, so put resource cleanup in the provider's `finally` block.

An `asyncio.create_task()` call can outlive the response. If the task
needs its own session, pass the job data and open
`async with container.ascoped_context("request", isolated=True)` inside
the task. Resolve the session there.

## WebSocket support

`AnyDI` supports WebSocket endpoints in FastAPI with a dedicated `websocket` scope for connection-specific state. The `websocket` scope is registered automatically when you call `anydi.ext.fastapi.install()`.

### WebSocket scope

The `websocket` scope has `request` as parent scope. The hierarchy is: `singleton` → `request` → `websocket`. This means websocket-scoped dependencies can use both request-scoped and singleton dependencies.

The `websocket` scope lets you create dependencies that:

- Are created one time per WebSocket connection
- Stay alive for all messages in a connection
- Are cleaned up automatically when the connection closes
- Are isolated between different connections
- Can use request-scoped and singleton dependencies

### Basic WebSocket example

Here's a simple example of using dependency injection in a WebSocket endpoint:

```python
from fastapi import FastAPI, WebSocket
from starlette.middleware import Middleware

import anydi.ext.fastapi
from anydi import Container, Provide
from anydi.ext.fastapi import RequestScopedMiddleware


class ConnectionState:
    def __init__(self) -> None:
        self.message_count = 0

    def process(self, message: str) -> str:
        self.message_count += 1
        return f"Message #{self.message_count}: {message}"


container = Container()
# `install()` registers this scope too, but the providers below need it now.
container.register_scope("websocket", parents=["request"])


@container.provider(scope="websocket")
def connection_state() -> ConnectionState:
    return ConnectionState()


app = FastAPI(
    middleware=[
        Middleware(RequestScopedMiddleware, container=container),
    ]
)


@app.websocket("/ws/echo")
async def websocket_echo(
    websocket: WebSocket, state: Provide[ConnectionState],
) -> None:
    await websocket.accept()
    try:
        while True:
            data = await websocket.receive_text()
            if data == "quit":
                break
            response = state.process(data)
            await websocket.send_text(response)
    finally:
        await websocket.close()


anydi.ext.fastapi.install(app, container)
```

In this example, each WebSocket connection gets its own `ConnectionState` instance that stays alive for all messages in that connection. When the connection closes, the instance is cleaned up automatically.

### Resource cleanup

WebSocket-scoped dependencies support automatic cleanup using generator-based providers:

```python
from collections.abc import Iterator


@container.provider(scope="websocket")
def database_connection() -> Iterator[DatabaseConnection]:
    # Setup: Create connection
    conn = DatabaseConnection()
    print(f"WebSocket connection opened: {conn.id}")

    yield conn

    # Cleanup: Close connection when WebSocket disconnects
    conn.close()
    print(f"WebSocket connection closed: {conn.id}")


@app.websocket("/ws/database")
async def websocket_database(
    websocket: WebSocket,
    db: Provide[DatabaseConnection],
) -> None:
    await websocket.accept()
    # Use the database connection
    data = await websocket.receive_text()
    result = await db.query(data)
    await websocket.send_json(result)
    await websocket.close()
    # Cleanup automatically happens here
```

### Accessing WebSocket object

The middleware puts the `WebSocket` into the context. Register it with `from_context=True`, and `request` and `websocket` scoped providers can take it as a parameter:

```python
from dataclasses import dataclass
from typing import Any

from starlette.websockets import WebSocket

container.register(WebSocket, scope="websocket", from_context=True)


@dataclass
class ConnectionInfo:
    client: str
    headers: dict[str, Any]


@container.provider(scope="websocket")
def connection_info(websocket: WebSocket) -> ConnectionInfo:
    return ConnectionInfo(
        client=websocket.client.host if websocket.client else "unknown",
        headers=dict(websocket.headers),
    )


@app.websocket("/ws/info")
async def websocket_info(
    websocket: WebSocket,
    info: Provide[ConnectionInfo],
) -> None:
    await websocket.accept()
    await websocket.send_json(info)
    await websocket.close()
```

### Concurrent connections

Each WebSocket connection maintains its own isolated scope:

```python
# Connection 1 gets its own ConnectionState instance
# Connection 2 gets a different ConnectionState instance
# They don't interfere with each other

@app.websocket("/ws/concurrent")
async def websocket_concurrent(
    websocket: WebSocket,
    state: Provide[ConnectionState],
) -> None:
    await websocket.accept()
    # Each connection has isolated state
    while True:
        data = await websocket.receive_text()
        # state.message_count is independent per connection
        response = state.process(data)
        await websocket.send_text(response)
```

### Scope hierarchy

Since `websocket` inherits from `request` scope, websocket-scoped providers can inject request-scoped dependencies:

```python
import uuid


@container.provider(scope="request")
def request_id() -> str:
    return str(uuid.uuid4())


@container.provider(scope="websocket")
def connection_tracker(request_id: str) -> ConnectionTracker:
    return ConnectionTracker(connection_id=request_id)
```
