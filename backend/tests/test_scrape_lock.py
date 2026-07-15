"""Unit tests for the per-university Redis scrape lock (fake redis)."""

import asyncio
from typing import Any

from app.services import scrape_lock


class FakeRedis:
    """Just enough of redis.asyncio for the lock: set-nx-ex, get, eval."""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.last_ttl: int | None = None

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> Any:
        if nx and key in self.store:
            return None
        self.store[key] = value
        self.last_ttl = ex
        return True

    async def get(self, key: str) -> Any:
        return self.store.get(key)

    async def eval(self, script: str, numkeys: int, key: str, arg: str) -> int:
        if self.store.get(key) == arg:
            del self.store[key]
            return 1
        return 0


def test_acquire_blocks_second_acquire_until_released() -> None:
    redis = FakeRedis()

    assert asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1")) is True
    assert asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-2")) is False
    assert asyncio.run(scrape_lock.holder(redis, "uni-x")) == "task-1"
    assert redis.last_ttl == scrape_lock.SCRAPE_LOCK_TTL_SECONDS

    asyncio.run(scrape_lock.release(redis, "uni-x", "task-1"))

    assert asyncio.run(scrape_lock.holder(redis, "uni-x")) is None
    assert asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-2")) is True


def test_locks_are_per_university() -> None:
    redis = FakeRedis()

    assert asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1")) is True
    assert asyncio.run(scrape_lock.acquire(redis, "uni-y", "task-2")) is True


def test_release_by_non_owner_keeps_the_lock() -> None:
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1"))

    # e.g. a task that outlived the TTL trying to release a newer run's lock
    asyncio.run(scrape_lock.release(redis, "uni-x", "task-stale"))

    assert asyncio.run(scrape_lock.holder(redis, "uni-x")) == "task-1"


def test_lock_kinds_are_independent_namespaces() -> None:
    redis = FakeRedis()

    assert asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1")) is True
    assert asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-2", kind="cutover")) is True
    assert asyncio.run(scrape_lock.holder(redis, "uni-x", kind="cutover")) == "task-2"

    asyncio.run(scrape_lock.release(redis, "uni-x", "task-2", kind="cutover"))

    assert asyncio.run(scrape_lock.holder(redis, "uni-x", kind="cutover")) is None
    assert asyncio.run(scrape_lock.holder(redis, "uni-x")) == "task-1"  # scrape lock untouched


def test_holder_decodes_bytes_values() -> None:
    # the real client returns bytes when decode_responses is off
    redis = FakeRedis()
    redis.store["scrape_lock:uni-x"] = b"task-1"

    assert asyncio.run(scrape_lock.holder(redis, "uni-x")) == "task-1"
