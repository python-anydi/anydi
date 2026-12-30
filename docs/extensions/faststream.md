# FastStream extension

Use `Provide[T]` or `Inject()` to inject a dependency into a
[`FastStream`](https://faststream.airt.ai/latest/) subscriber. The extension
supports `FastStream` 0.6 and 0.7.

## Redis setup

Install the `redis` extra for `FastStream` so your package manager selects
a compatible Python client. For `redis-py` 8, use `FastStream` 0.7.5 or
later in the 0.7 series.

```sh
pip install anydi "faststream[redis]>=0.7.5,<0.8" "redis>=8,<9"
```

If you use `FastStream` 0.6, keep its compatible client. You can connect
to a Redis 8 server over TCP with `redis-py` 5. With `FastStream` 0.6.7 and
`redis-py` 5.3.1, use a `redis://` URL. The client rejects the
`socket_keepalive` option on a Unix socket.

## Inject a service

Register your subscribers and include any routers before calling
`anydi.ext.faststream.install()`. It checks the dependencies of each
handler registered on the broker at that point.

```python
from faststream.redis import RedisBroker

import anydi.ext.faststream
from anydi import Container, Provide


class GreetingService:
    async def greet(self, name: str) -> str:
        return f"Hello, {name}"


container = Container()


@container.provider(scope="singleton")
def greeting_service() -> GreetingService:
    return GreetingService()


broker = RedisBroker()


@broker.subscriber("greetings")
async def handle_greeting(
    name: str,
    service: Provide[GreetingService],
) -> str:
    return await service.greet(name=name)


anydi.ext.faststream.install(broker, container)
```

!!! note

    To detect a dependency type, provide a valid type annotation.

    `Provide[Service]` is equivalent to `Annotated[Service, Inject()]`.

You can also use the `Inject()` marker as a default value:

```python
from anydi import Inject


@broker.subscriber("greetings")
async def handle_greeting(
    name: str,
    service: GreetingService = Inject(),
) -> str:
    return await service.greet(name=name)
```

## Request-scoped dependencies

To use request-scoped dependencies with FastStream, use the `RequestScopedMiddleware` that wraps message handlers in request context. This is useful for message-level resources:

```python
import uuid

from faststream.redis import RedisBroker

import anydi.ext.faststream
from anydi import Container, Provide
from anydi.ext.faststream import RequestScopedMiddleware


class MessageLogger:
    def __init__(self) -> None:
        self.message_id = str(uuid.uuid4())

    def log(self, text: str) -> None:
        print(f"[{self.message_id}] {text}")


container = Container()


@container.provider(scope="request")
def message_logger() -> MessageLogger:
    return MessageLogger()


broker = RedisBroker(middlewares=(RequestScopedMiddleware,))


@broker.subscriber("orders.process")
async def process_order(
    order_id: str,
    logger: Provide[MessageLogger],
) -> None:
    logger.log(f"Processing order {order_id}")
    logger.log("Order processed successfully")


anydi.ext.faststream.install(broker, container)
```

`RequestScopedMiddleware` opens a fresh request context for each message.
Two concurrent messages get separate request-scoped instances even when
you publish both from the same active request. When the handler returns,
raises or gets cancelled, the middleware exits the message scope and
restores the previous context.

### Retries and redelivery

When a broker delivers the same message through the middleware again,
the next attempt gets fresh request-scoped dependencies. This also applies
when a Redis Streams consumer reads a pending entry again. Configure
acknowledgements and redelivery in the broker.

A retry loop inside a handler stays in the same scope. If each attempt
needs a separate transaction, open
`async with container.ascoped_context("request", isolated=True)` inside
the loop and resolve the transaction in that block. A dependency you
received as a handler argument still belongs to the original scope.

## Custom scoped dependencies

You can use custom scopes with FastStream by creating custom middleware for your scope:

```python
from functools import cached_property
from typing import Any

from faststream import BaseMiddleware, StreamMessage
from faststream.redis import RedisBroker

import anydi.ext.faststream
from anydi import Container, Provide
from anydi.ext.faststream import get_container_from_context


class BatchContext:
    def __init__(self, batch_id: str) -> None:
        self.batch_id = batch_id
        self.processed_count = 0


container = Container()

# Register custom "batch" scope
container.register_scope("batch")


@container.provider(scope="batch")
def batch_context() -> BatchContext:
    return BatchContext(batch_id="batch-123")


class BatchScopedMiddleware(BaseMiddleware):
    @cached_property
    def container(self) -> Container:
        return get_container_from_context(self.context)

    async def consume_scope(
        self, call_next: Any, msg: StreamMessage[Any]
    ) -> Any:
        async with self.container.ascoped_context("batch"):
            return await call_next(msg)


broker = RedisBroker(middlewares=(BatchScopedMiddleware,))


@broker.subscriber("batch.process")
async def process_message(
    message: str,
    ctx: Provide[BatchContext],
) -> None:
    ctx.processed_count += 1
    print(f"Batch {ctx.batch_id}: Processed {ctx.processed_count} messages")


anydi.ext.faststream.install(broker, container)
```

This example reuses an active `batch` scope. To share state across several
messages, open that scope around the whole batch and ensure the handlers
inherit it. Without an existing batch scope, each call opens its own.
