import asyncio

import anyio
import pytest

from anydi._async_lock import AsyncRLock


@pytest.mark.anyio
async def test_cancelled_handoff_preserves_waiter_order() -> None:
    lock = AsyncRLock()
    entered = []

    async def waiter(name: str) -> None:
        async with lock:
            entered.append(name)

    async with asyncio.timeout(2):
        async with lock:
            async with lock:
                assert lock._lock is None
                first = asyncio.create_task(waiter("first"))
                await asyncio.sleep(0)
                second = asyncio.create_task(waiter("second"))
                await asyncio.sleep(0)
            assert lock._lock is not None
            assert not entered

        first.cancel()
        await waiter("owner")
        with pytest.raises(asyncio.CancelledError):
            await first
        await second
        assert entered == ["second", "owner"]


@pytest.mark.anyio
async def test_reused_lock_observes_current_cancel_scope() -> None:
    lock = AsyncRLock()
    async with lock:
        pass

    with anyio.CancelScope() as scope:
        scope.cancel()
        with anyio.CancelScope(shield=True):
            async with lock:
                pass
        async with lock:
            raise AssertionError("Acquired a lock after leaving the shield")

    async with lock:
        pass


@pytest.mark.anyio
async def test_cancelled_scope_does_not_acquire_free_lock() -> None:
    lock = AsyncRLock()
    with anyio.CancelScope() as scope:
        scope.cancel()
        async with lock:
            raise AssertionError("A cancelled scope acquired the lock")

    async with lock:
        pass


@pytest.mark.anyio
async def test_pending_task_cancellation_does_not_acquire_free_lock() -> None:
    lock = AsyncRLock()

    async def cancel_before_acquiring() -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        async with lock:
            raise AssertionError("A cancelled task acquired the lock")

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(cancel_before_acquiring())

    async with lock:
        pass


@pytest.mark.anyio
async def test_cancelled_waiter_does_not_block_next_waiter() -> None:
    lock = AsyncRLock()
    entered = []

    async def waiter(name: str) -> None:
        async with lock:
            entered.append(name)

    with anyio.fail_after(2):
        async with lock:
            async with lock:
                first = asyncio.create_task(waiter("first"))
                second = asyncio.create_task(waiter("second"))
                await asyncio.sleep(0)
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
            await asyncio.sleep(0)
            assert not entered
        await second
    assert entered == ["second"]


@pytest.mark.anyio
async def test_async_rlock_context_manager_is_reentrant() -> None:
    lock = AsyncRLock()

    async with lock:
        async with lock:
            # acquiring twice in the same task should succeed without blocking
            await anyio.sleep(0)


@pytest.mark.anyio
async def test_async_rlock_allows_manual_reentrancy() -> None:
    lock = AsyncRLock()

    await lock.acquire()
    await lock.acquire()

    lock.release()
    lock.release()


@pytest.mark.anyio
async def test_async_rlock_disallows_release_from_other_task() -> None:
    lock = AsyncRLock()

    async def owner() -> None:
        await lock.acquire()
        await anyio.sleep(0.1)
        lock.release()

    async def intruder() -> None:
        await anyio.sleep(0)
        with pytest.raises(RuntimeError):
            lock.release()

    async with anyio.create_task_group() as tg:
        tg.start_soon(owner)
        tg.start_soon(intruder)
