from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, Any


async def acquire_thread_lock(lock: Any) -> None:
    """Wait for a thread lock across event loops without blocking a worker.

    Nonblocking acquisition keeps cancellation from leaving an orphaned worker
    that acquires the lock after its coroutine has already exited.
    """
    while not lock.acquire(blocking=False):
        await asyncio.sleep(0.01)


@asynccontextmanager
async def async_thread_lock(lock: Any) -> AsyncIterator[None]:
    await acquire_thread_lock(lock)
    try:
        yield
    finally:
        lock.release()
