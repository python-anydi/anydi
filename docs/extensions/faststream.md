# FastStream extension

[`FastStream`](https://faststream.airt.ai/latest/) resolves dependencies with [`FastDepends`](https://github.com/Lancetnik/FastDepends), so `AnyDI` slots into it the same way as into `FastAPI`: use the `Provide[...]` annotation or the `Inject()` marker in place of `Depends`.

!!! warning "Version Requirement"

    Only FastStream >= 0.6 is supported. There are breaking changes between FastStream 0.5 and 0.6 versions that make earlier versions incompatible with this extension.

Here's an example of how to make them work together:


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
