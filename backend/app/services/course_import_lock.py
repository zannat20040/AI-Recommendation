"""Global mutex preventing two CRM course-import commits from running
concurrently -- the real risk (per user's explicit sequencing-worry,
2026-09-26 planning discussion): two overlapping commit_session runs could
each independently decide the same new CRM course doesn't exist in our DB
yet (both read "not found" before either writes), and both insert it,
producing a real duplicate row.

Deliberately much simpler than scrape_lock.py's per-university,
Celery-task-aliveness-checked lock: this is a single GLOBAL key, not
per-university -- one commit run touches many universities in one pass, so
a per-university lock wouldn't actually prevent the overlap this exists to
catch (two runs could still interleave across different universities).
commit_session also runs as a plain FastAPI BackgroundTask, not a Celery
task, so there's no task_is_alive() to check the way scrape_lock.py does;
a plain TTL dead-man's-switch is the whole safety net here.
"""

from redis.asyncio import Redis

_LOCK_KEY = "course_import_commit_lock"
# Dead-man's-switch only, not a real run-time cap -- a full ~44k-row real
# catalog commit should finish well within this; if a crash leaves the
# lock held, it self-clears after this long rather than jamming the
# feature forever until someone notices and clears Redis by hand.
LOCK_TTL_SECONDS = 2 * 60 * 60

_RELEASE_IF_OWNER = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


async def acquire(redis: Redis, session_id: str) -> bool:
    """True if this session now owns the lock; False if a different
    commit is already in flight."""
    return bool(await redis.set(_LOCK_KEY, session_id, nx=True, ex=LOCK_TTL_SECONDS))


async def holder(redis: Redis) -> str | None:
    value = await redis.get(_LOCK_KEY)
    if value is None:
        return None
    return value.decode() if isinstance(value, bytes) else str(value)


async def release(redis: Redis, session_id: str) -> None:
    """Compare-and-delete: only the run that owns the lock may release it,
    so a slow-finishing run can never release a DIFFERENT, newer commit's
    lock out from under it."""
    await redis.eval(_RELEASE_IF_OWNER, 1, _LOCK_KEY, session_id)
