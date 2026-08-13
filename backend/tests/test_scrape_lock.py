"""Unit tests for the per-university Redis scrape lock (fake redis)."""

import asyncio
import time
from typing import Any

from app.services import scrape_lock


class FakeRedis:
    """Just enough of redis.asyncio for the lock: set-nx-ex, get, delete, eval, ttl."""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.ttl_store: dict[str, int] = {}
        self.last_ttl: int | None = None

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> Any:
        if nx and key in self.store:
            return None
        self.store[key] = value
        self.last_ttl = ex
        if ex is not None:
            self.ttl_store[key] = ex
        return True

    async def get(self, key: str) -> Any:
        return self.store.get(key)

    async def delete(self, key: str) -> None:
        self.store.pop(key, None)
        self.ttl_store.pop(key, None)

    async def eval(self, script: str, numkeys: int, key: str, *args: Any) -> int:
        owner_arg = args[0]
        if self.store.get(key) != owner_arg:
            return 0
        if "del" in script:  # _RELEASE_IF_OWNER
            del self.store[key]
            self.ttl_store.pop(key, None)
        else:  # _RENEW_IF_OWNER
            self.ttl_store[key] = int(args[1])
        return 1

    async def ttl(self, key: str) -> int:
        # -2 = key absent, matching real Redis semantics
        if key not in self.store:
            return -2
        return self.ttl_store.get(key, -1)

    def set_remaining_ttl(self, key: str, remaining: int) -> None:
        """Test-only helper: simulate time having passed since acquire()."""
        self.ttl_store[key] = remaining

    def set_started_seconds_ago(
        self, master_university_id: str, seconds: int, kind: str = "scrape"
    ) -> None:
        """Test-only helper: backdate the started-at marker elapsed_seconds reads."""
        self.store[f"{kind}_lock_started:{master_university_id}"] = str(int(time.time()) - seconds)


def test_acquire_blocks_second_acquire_until_released() -> None:
    redis = FakeRedis()

    assert asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1")) is True
    assert asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-2")) is False
    assert asyncio.run(scrape_lock.holder(redis, "uni-x")) == "task-1"
    assert redis.ttl_store["scrape_lock:uni-x"] == scrape_lock.SCRAPE_LOCK_TTL_SECONDS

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


def test_renew_extends_ttl_for_the_owner() -> None:
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1"))
    redis.set_remaining_ttl("scrape_lock:uni-x", 5)  # simulate time having passed

    assert asyncio.run(scrape_lock.renew(redis, "uni-x", "task-1")) is True
    assert redis.ttl_store["scrape_lock:uni-x"] == scrape_lock.SCRAPE_LOCK_TTL_SECONDS


def test_renew_by_non_owner_does_nothing() -> None:
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1"))
    redis.set_remaining_ttl("scrape_lock:uni-x", 5)

    assert asyncio.run(scrape_lock.renew(redis, "uni-x", "task-stale")) is False
    assert redis.ttl_store["scrape_lock:uni-x"] == 5  # untouched


def test_renew_does_not_reset_elapsed_seconds() -> None:
    # the whole point of tracking started-at separately: a long-running but
    # still-alive task renews its TTL repeatedly without ever looking "fresh"
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1"))
    redis.set_started_seconds_ago("uni-x", 300)

    asyncio.run(scrape_lock.renew(redis, "uni-x", "task-1"))

    assert asyncio.run(scrape_lock.elapsed_seconds(redis, "uni-x")) == 300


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


async def _always_alive(task_id: str) -> bool:
    return True


async def _always_dead(task_id: str) -> bool:
    return False


def test_takeover_acquires_a_free_lock_without_takeover() -> None:
    redis = FakeRedis()

    acquired, takeover = asyncio.run(
        scrape_lock.acquire_with_stale_takeover(redis, "uni-x", "task-2", "cutover", _always_dead)
    )

    assert (acquired, takeover) == (True, False)


def test_takeover_respects_a_live_owner() -> None:
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1", kind="cutover"))

    acquired, takeover = asyncio.run(
        scrape_lock.acquire_with_stale_takeover(redis, "uni-x", "task-2", "cutover", _always_alive)
    )

    assert (acquired, takeover) == (False, False)
    assert asyncio.run(scrape_lock.holder(redis, "uni-x", kind="cutover")) == "task-1"


def test_takeover_steals_a_dead_owners_lock() -> None:
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-dead", kind="cutover"))

    acquired, takeover = asyncio.run(
        scrape_lock.acquire_with_stale_takeover(redis, "uni-x", "task-2", "cutover", _always_dead)
    )

    assert (acquired, takeover) == (True, True)
    assert asyncio.run(scrape_lock.holder(redis, "uni-x", kind="cutover")) == "task-2"


def test_no_takeover_when_owner_releases_during_the_aliveness_check() -> None:
    # observed race: the short-lived owner finishes (terminal state -> "dead")
    # and releases its lock while task_is_alive is still running
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1", kind="cutover"))

    async def finishes_and_releases(task_id: str) -> bool:
        await scrape_lock.release(redis, "uni-x", task_id, kind="cutover")
        return False

    acquired, takeover = asyncio.run(
        scrape_lock.acquire_with_stale_takeover(
            redis, "uni-x", "task-2", "cutover", finishes_and_releases
        )
    )

    assert (acquired, takeover) == (True, False)  # plain acquire, no takeover reported
    assert asyncio.run(scrape_lock.holder(redis, "uni-x", kind="cutover")) == "task-2"


def test_elapsed_seconds_is_none_when_no_lock_is_held() -> None:
    redis = FakeRedis()

    assert asyncio.run(scrape_lock.elapsed_seconds(redis, "uni-x")) is None


def test_elapsed_seconds_is_near_zero_right_after_acquiring() -> None:
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1"))

    # fresh acquire: remaining TTL == full TTL, so elapsed == 0
    assert asyncio.run(scrape_lock.elapsed_seconds(redis, "uni-x")) == 0


def test_elapsed_seconds_reflects_real_time_passed() -> None:
    # real incident (2026-08-05): a bare 409 gave no indication of whether
    # the in-flight run started 10 seconds or 25 minutes ago. Tracked via a
    # separate started-at marker (not the lock's own TTL) since renew()
    # keeps re-arming that TTL for a still-running task -- see 2026-08-13
    # note in scrape_lock.py's elapsed_seconds docstring.
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1"))
    redis.set_started_seconds_ago("uni-x", 137)

    assert asyncio.run(scrape_lock.elapsed_seconds(redis, "uni-x")) == 137


def test_elapsed_seconds_respects_kind_namespacing() -> None:
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1", kind="cutover"))

    assert asyncio.run(scrape_lock.elapsed_seconds(redis, "uni-x", kind="cutover")) == 0
    assert asyncio.run(scrape_lock.elapsed_seconds(redis, "uni-x", kind="scrape")) is None


def test_no_steal_when_a_third_task_grabs_the_freed_lock_mid_check() -> None:
    redis = FakeRedis()
    asyncio.run(scrape_lock.acquire(redis, "uni-x", "task-1", kind="cutover"))

    async def released_then_regrabbed(task_id: str) -> bool:
        await scrape_lock.release(redis, "uni-x", task_id, kind="cutover")
        await scrape_lock.acquire(redis, "uni-x", "task-3", kind="cutover")
        return False

    acquired, takeover = asyncio.run(
        scrape_lock.acquire_with_stale_takeover(
            redis, "uni-x", "task-2", "cutover", released_then_regrabbed
        )
    )

    assert (acquired, takeover) == (False, False)  # the new owner's lock is untouchable
    assert asyncio.run(scrape_lock.holder(redis, "uni-x", kind="cutover")) == "task-3"
