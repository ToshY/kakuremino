"""One browser solve per host at a time, and a cap per engine (`max_concurrent`).

Both wait at most `timeout` seconds, then raise `WaitedTooLong`: the router makes that a failed attempt,
so the chain goes on and a caller never waits for ever.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class WaitedTooLong(Exception):
    pass


async def _acquire(lock: asyncio.Lock | asyncio.Semaphore, timeout: float) -> None:
    try:
        async with asyncio.timeout(timeout):
            await lock.acquire()
    except TimeoutError:
        raise WaitedTooLong from None


class HostLocks:
    """A host's lock is dropped when nobody holds or waits for it."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._users: dict[str, int] = {}

    @asynccontextmanager
    async def hold(self, host: str, timeout: float) -> AsyncIterator[None]:
        lock = self._locks.setdefault(host, asyncio.Lock())
        self._users[host] = self._users.get(host, 0) + 1
        try:
            await _acquire(lock, timeout)
            try:
                yield
            finally:
                lock.release()
        finally:
            self._users[host] -= 1
            if not self._users[host]:
                del self._users[host], self._locks[host]

    def __len__(self) -> int:
        return len(self._locks)


class Slots:
    def __init__(self, size: int) -> None:
        self.size = size
        self.busy = 0
        self.waiting = 0
        self._semaphore = asyncio.Semaphore(size)

    @asynccontextmanager
    async def hold(self, timeout: float) -> AsyncIterator[None]:
        self.waiting += 1
        try:
            await _acquire(self._semaphore, timeout)
        finally:
            self.waiting -= 1
        self.busy += 1
        try:
            yield
        finally:
            self.busy -= 1
            self._semaphore.release()
