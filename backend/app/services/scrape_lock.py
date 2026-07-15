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


async def release(
    redis: Redis, master_university_id: str, task_id: str, kind: str = "scrape"
) -> None:
    """Release the lock, but only if this task still owns it."""
    await redis.eval(_RELEASE_IF_OWNER, 1, _key(master_university_id, kind), task_id)
