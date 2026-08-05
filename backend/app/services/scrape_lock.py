"""Per-university run locks in Redis (scrape and cutover).

The enqueue endpoint acquires the lock (value = the Celery task id it is about
to enqueue) before enqueueing; a second request while it is held gets a 409
with the in-flight task id. The worker releases the lock when the task
finishes or fails. The TTL is a safety net: if a worker dies without
releasing, the university becomes lockable again after it expires.

`kind` namespaces the lock: "scrape" (default) and "cutover" are independent
keys. A cutover additionally takes the scrape lock for its duration so a
scrape can never insert staging chunks mid-flip (and vice versa).
"""

from collections.abc import Awaitable, Callable

from redis.asyncio import Redis

SCRAPE_LOCK_TTL_SECONDS = 30 * 60  # far above a normal ~30s run, well below "stuck forever"

# compare-and-delete: only the run that owns the lock may release it, so a
# task outliving the TTL cannot release the lock of a newer run
_RELEASE_IF_OWNER = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


def _key(master_university_id: str, kind: str) -> str:
    return f"{kind}_lock:{master_university_id}"


async def acquire(
    redis: Redis, master_university_id: str, task_id: str, kind: str = "scrape"
) -> bool:
    """Take the lock for this university; False if a run is already in flight."""
    return bool(
        await redis.set(
            _key(master_university_id, kind), task_id, nx=True, ex=SCRAPE_LOCK_TTL_SECONDS
        )
    )


async def holder(redis: Redis, master_university_id: str, kind: str = "scrape") -> str | None:
    """Task id currently holding the lock, or None."""
    value = await redis.get(_key(master_university_id, kind))
    if value is None:
        return None
    return value.decode() if isinstance(value, bytes) else str(value)


async def elapsed_seconds(
    redis: Redis, master_university_id: str, kind: str = "scrape"
) -> int | None:
    """How long the lock has been held, or None if it isn't held right now.

    Derived from the TTL, not a separately-tracked start time -- the lock is
    acquired synchronously right before the task is enqueued (see
    enqueue_scrape/enqueue_cutover), so `TTL_SECONDS - remaining_ttl` is the
    real elapsed time to within a second, with no extra Redis key needed.
    Real UX use: a 409 can tell the user how long the in-flight run has been
    going, not just that one exists (2026-08-05 -- a bare 409 gave zero
    indication of whether this is 10 seconds or 25 minutes along).
    """
    remaining = await redis.ttl(_key(master_university_id, kind))
    if remaining < 0:  # -2 = key absent, -1 = no TTL set (should never happen here)
        return None
    return max(0, SCRAPE_LOCK_TTL_SECONDS - remaining)


async def release(
    redis: Redis, master_university_id: str, task_id: str, kind: str = "scrape"
) -> None:
    """Release the lock, but only if this task still owns it."""
    await redis.eval(_RELEASE_IF_OWNER, 1, _key(master_university_id, kind), task_id)


async def acquire_with_stale_takeover(
    redis: Redis,
    master_university_id: str,
    task_id: str,
    kind: str,
    task_is_alive: Callable[[str], Awaitable[bool]],
) -> tuple[bool, bool]:
    """Acquire the lock, taking over a stale one whose owning task is dead.

    Returns (acquired, stale_takeover). A held lock is stolen only when
    `task_is_alive` says its owner is provably dead (started but on no
    worker, or already finished); the steal itself is the compare-and-delete
    release keyed to the dead owner's task id, so a live task's lock can
    never be taken by mistake.
    """
    if await acquire(redis, master_university_id, task_id, kind):
        return True, False
    owner = await holder(redis, master_university_id, kind)
    if owner is None:  # released between our two calls — plain retry
        return await acquire(redis, master_university_id, task_id, kind), False
    if await task_is_alive(owner):
        return False, False
    # the aliveness check takes seconds — the owner may have finished and
    # released in the meantime. Only a lock STILL held by the dead owner is a
    # genuine takeover; a freed lock is a plain acquire (no takeover, so the
    # worker skips the crash-recovery consistency scan).
    if await holder(redis, master_university_id, kind) != owner:
        return await acquire(redis, master_university_id, task_id, kind), False
    await release(redis, master_university_id, owner, kind)
    return await acquire(redis, master_university_id, task_id, kind), True
