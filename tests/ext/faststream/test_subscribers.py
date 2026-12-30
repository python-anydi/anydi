import asyncio
import os
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from faststream.exceptions import NackMessage
from faststream.redis import RedisBroker, RedisRouter, StreamSub, TestRedisBroker
from pydantic import BaseModel
from redis.asyncio import Redis

import anydi.ext.faststream
from anydi import Container, Inject, Provide
from anydi.ext.faststream import RequestScopedMiddleware

from tests.ext.fixtures import MailService


class EmailMessage(BaseModel):
    to: str
    subject: str
    body: str


class RequestContext:
    def __init__(self, request_id: str) -> None:
        self.request_id = request_id


container = Container()


@container.provider(scope="singleton")
def provide_mail_service() -> MailService:
    return MailService()


@container.provider(scope="request")
def request_context() -> RequestContext:
    return RequestContext(request_id="test-123")


# Storage for test results
_request_context_results: list[str] = []
_email_results: list[tuple[str, str]] = []


@pytest.fixture(scope="session")
def broker() -> RedisBroker:
    broker = RedisBroker(middlewares=(RequestScopedMiddleware,))

    # Subscriber with Inject() marker
    @broker.subscriber("email.send")
    async def send_email_with_inject(
        message: EmailMessage,
        mail_service: MailService = Inject(),
    ) -> None:
        result = await mail_service.send_mail(
            email=message.to, message=f"{message.subject}: {message.body}"
        )
        _email_results.append((result.email, result.message))

    # Subscriber with Provide annotation
    @broker.subscriber("email.notify")
    async def send_notification_with_provide(
        message: EmailMessage,
        mail_service: Provide[MailService],
    ) -> None:
        result = await mail_service.send_mail(
            email=message.to, message=f"{message.subject}: {message.body}"
        )
        _email_results.append((result.email, result.message))

    # Request-scoped subscriber with Inject() marker
    @broker.subscriber("request.process.inject")
    async def process_request_inject(
        message: str,
        ctx: RequestContext = Inject(),
    ) -> None:
        _request_context_results.append(f"{message}:{ctx.request_id}")

    # Request-scoped subscriber with Provide annotation
    @broker.subscriber("request.process.provide")
    async def process_request_provide(
        message: str,
        ctx: Provide[RequestContext],
    ) -> None:
        _request_context_results.append(f"{message}:{ctx.request_id}")

    # One subscriber carrying two handlers, not just the first one
    multi = broker.subscriber("email.multi")

    @multi(filter=lambda msg: msg.content_type == "application/json")
    async def send_multi_json(
        message: EmailMessage,
        mail_service: MailService = Inject(),
    ) -> None:
        result = await mail_service.send_mail(email=message.to, message="json")
        _email_results.append((result.email, result.message))

    @multi
    async def send_multi_text(
        message: str,
        mail_service: MailService = Inject(),
    ) -> None:
        result = await mail_service.send_mail(email=message, message="text")
        _email_results.append((result.email, result.message))

    anydi.ext.faststream.install(broker, container)

    return broker


async def test_singleton_dependency_with_inject_marker(
    broker: RedisBroker,
) -> None:
    """Test singleton dependency injection using Inject() marker."""
    _email_results.clear()

    async with TestRedisBroker(broker) as br:
        await br.publish(
            EmailMessage(
                to="user@example.com",
                subject="Welcome",
                body="Thanks for signing up!",
            ),
            channel="email.send",
        )

    assert len(_email_results) == 1
    assert _email_results[0] == ("user@example.com", "Welcome: Thanks for signing up!")


async def test_singleton_dependency_with_provide_annotation(
    broker: RedisBroker,
) -> None:
    """Test singleton dependency injection using Provide[T] annotation."""
    _email_results.clear()

    async with TestRedisBroker(broker) as br:
        await br.publish(
            EmailMessage(
                to="admin@example.com",
                subject="Alert",
                body="System notification",
            ),
            channel="email.notify",
        )

    assert len(_email_results) == 1
    assert _email_results[0] == ("admin@example.com", "Alert: System notification")


async def test_every_handler_of_a_subscriber_is_injected(
    broker: RedisBroker,
) -> None:
    """Test injection into the second handler registered on one subscriber."""
    _email_results.clear()

    async with TestRedisBroker(broker) as br:
        await br.publish("user@example.com", channel="email.multi")

    assert _email_results == [("user@example.com", "text")]


async def test_request_scoped_dependency_with_inject_marker(
    broker: RedisBroker,
) -> None:
    """Test request-scoped dependency injection with middleware using Inject()."""
    _request_context_results.clear()

    async with TestRedisBroker(broker) as br:
        await br.publish("order-1001", channel="request.process.inject")

    assert _request_context_results == ["order-1001:test-123"]


async def test_request_scoped_dependency_with_provide_annotation(
    broker: RedisBroker,
) -> None:
    """Test request-scoped dependency injection with middleware using Provide[T]."""
    _request_context_results.clear()

    async with TestRedisBroker(broker) as br:
        await br.publish("payment-2002", channel="request.process.provide")

    assert _request_context_results == ["payment-2002:test-123"]


async def test_router_stream_uses_broker_container() -> None:
    router = RedisRouter()
    seen: list[RequestContext] = []

    @router.subscriber(stream=StreamSub("jobs", group="workers", consumer="one"))
    async def handle(message: str, ctx: Provide[RequestContext]) -> None:
        seen.append(ctx)

    broker = RedisBroker(middlewares=(RequestScopedMiddleware,))
    broker.include_router(router)
    services = Container()
    expected = RequestContext("worker")
    services.register(RequestContext, lambda: expected, scope="request")
    anydi.ext.faststream.install(broker, services)

    async with TestRedisBroker(broker) as br:
        await br.publish("job", stream="jobs")
    assert seen == [expected]


async def test_redis_worker_releases_each_message_scope() -> None:
    url = os.getenv("ANYDI_TEST_REDIS_URL")
    if not url:
        raise pytest.skip.Exception("Set ANYDI_TEST_REDIS_URL to test a Redis server")

    queue = f"anydi-{uuid4().hex}"
    broker = RedisBroker(url, middlewares=(RequestScopedMiddleware,))
    services = Container()
    received: list[tuple[str, RequestContext]] = []
    closed: list[RequestContext] = []
    done = asyncio.Event()

    @services.provider(scope="request")
    async def context() -> AsyncIterator[RequestContext]:
        value = RequestContext("worker")
        try:
            yield value
        finally:
            closed.append(value)
            if len(closed) == 2:
                done.set()

    @broker.subscriber(list=queue)
    async def handle(message: str, ctx: Provide[RequestContext]) -> None:
        received.append((message, ctx))

    anydi.ext.faststream.install(broker, services)
    async with broker:
        await broker.start()
        await broker.publish("first", list=queue)
        await broker.publish("second", list=queue)
        await asyncio.wait_for(done.wait(), timeout=10)

    assert [message for message, _ in received] == ["first", "second"]
    assert closed == [ctx for _, ctx in received]
    assert closed[0] is not closed[1]


async def test_concurrent_messages_inside_request() -> None:
    broker = RedisBroker(middlewares=(RequestScopedMiddleware,))
    services = Container()
    seen: list[RequestContext] = []
    closed: list[RequestContext] = []
    both_started = asyncio.Barrier(2)

    @services.provider(scope="request")
    async def context() -> AsyncIterator[RequestContext]:
        value = RequestContext("test")
        try:
            yield value
        finally:
            closed.append(value)

    @broker.subscriber("nested")
    async def handle(message: str, ctx: Provide[RequestContext]) -> None:
        seen.append(ctx)
        await both_started.wait()
        assert await services.aresolve(RequestContext) is ctx

    anydi.ext.faststream.install(broker, services)
    async with TestRedisBroker(broker) as br, services.arequest_context():
        parent = await services.aresolve(RequestContext)
        await asyncio.wait_for(
            asyncio.gather(
                br.publish("first", channel="nested"),
                br.publish("second", channel="nested"),
            ),
            timeout=5,
        )
        assert len(set(seen)) == 2
        assert parent not in seen
        assert set(closed) == set(seen)
        assert await services.aresolve(RequestContext) is parent
    assert closed[-1] is parent
    assert len(closed) == 3


@pytest.mark.parametrize("cancel", [True, False])
async def test_failed_message_releases_its_resource(cancel: bool) -> None:
    broker = RedisBroker(middlewares=(RequestScopedMiddleware,))
    services = Container()
    started = asyncio.Event()
    attempts: list[RequestContext] = []
    closed: list[RequestContext] = []

    @services.provider(scope="request")
    async def context() -> AsyncIterator[RequestContext]:
        value = RequestContext("test")
        try:
            yield value
        finally:
            await asyncio.sleep(0)
            closed.append(value)

    @broker.subscriber("fail")
    async def handle(message: str, ctx: Provide[RequestContext]) -> None:
        attempts.append(ctx)
        if len(attempts) > 1:
            return
        started.set()
        if cancel:
            await asyncio.Event().wait()
        raise ValueError("handler failed")

    anydi.ext.faststream.install(broker, services)
    async with TestRedisBroker(broker) as br, services.arequest_context():
        parent = await services.aresolve(RequestContext)
        if cancel:
            task = asyncio.create_task(br.publish("test", channel="fail"))
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(ValueError, match="handler failed"):
                await br.publish("test", channel="fail")
            # TestRedisBroker also delivers the handler error to its waiter.
            with pytest.raises(ValueError, match="handler failed"):
                await handle.wait_call(timeout=5)
        assert closed == attempts
        assert len(closed) == 1
        # A retry dispatched through the broker enters the middleware again.
        await br.publish("test", channel="fail")
        assert len(attempts) == 2
        assert attempts[0] is not attempts[1]
        assert closed == attempts
        assert parent not in closed
        assert await services.aresolve(RequestContext) is parent
    assert closed[-1] is parent
    assert len(closed) == 3


async def test_redis_redelivery_opens_a_new_scope() -> None:
    url = os.getenv("ANYDI_TEST_REDIS_URL")
    if not url:
        raise pytest.skip.Exception("Set ANYDI_TEST_REDIS_URL to test a Redis server")

    stream = f"anydi-{uuid4().hex}"
    container = Container()
    seen: list[tuple[str, RequestContext]] = []
    closed: list[RequestContext] = []
    done = asyncio.Event()

    @container.provider(scope="request")
    async def context() -> AsyncIterator[RequestContext]:
        ctx = RequestContext("worker")
        try:
            yield ctx
        finally:
            await asyncio.sleep(0)
            closed.append(ctx)
            done.set()

    async def consume(last_id: str) -> None:
        done.clear()
        broker = RedisBroker(url, middlewares=(RequestScopedMiddleware,))
        sub = StreamSub(stream, group="workers", consumer="one", last_id=last_id)

        @broker.subscriber(stream=sub)
        async def handler(message: str, ctx: Provide[RequestContext]) -> None:
            seen.append((message, ctx))
            if last_id == ">":
                raise NackMessage()

        anydi.ext.faststream.install(broker, container)
        async with broker:
            await broker.start()
            if last_id == ">":
                await broker.publish("job", stream=stream)
            await asyncio.wait_for(done.wait(), timeout=10)

    async with Redis.from_url(url) as client:
        try:
            await consume(">")
            assert (await client.xpending(stream, "workers"))["pending"] == 1
            # Reopen the same consumer on its pending entries, without publishing.
            await consume("0")
            assert (await client.xpending(stream, "workers"))["pending"] == 0
        finally:
            await client.delete(stream)

    assert [message for message, _ in seen] == ["job", "job"]
    assert closed == [ctx for _, ctx in seen]
    assert closed[0] is not closed[1]
