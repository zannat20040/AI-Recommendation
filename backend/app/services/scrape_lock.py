"""Per-university run locks in Redis (scrape and cutover).

The enqueue endpoint acquires the lock (value = the Celery task id it is about
to enqueue) before enqueueing; a second request while it is held gets a 409
with the in-flight task id. The worker releases the lock when the task
finishes or fails.

The TTL is a dead-man's-switch, not a "how long can a run take" cap: a
genuinely-running task calls renew() every worker.py._LOCK_RENEW_INTERVAL_SECONDS
to keep re-arming its own TTL, however long the real work takes. Only a task
that stops renewing -- the process crashed, was OOM-killed, or the whole
worker died -- lets the TTL actually lapse. Real incident (2026-08-13): before
this renewal loop existed, the TTL had to double as "how long could a real
crash plausibly go undetected," which meant a genuine crash held its lock for
however long that ceiling was (30 min) even though task_is_alive()'s
stale-takeover normally reclaims a dead task's lock within seconds -- the slow
path only fires when Celery's inspect() gets no reply from any worker at all
(the worker process itself is gone, not just busy), which is exactly a crash.
Renewal shrinks that ceiling without weakening the "never steal a live task's
lock" guarantee, since a live task keeps proving itself alive indefinitely.

`kind` namespaces the lock: "scrape" (default) and "cutover" are independent
keys. A cutover additionally takes the scrape lock for its duration so a
scrape can never insert staging chunks mid-flip (and vice versa).
"""

import asyncio
import time
from collections.abc import Awaitable, Callable

from redis.asyncio import Redis

# 4x this module's own renewal interval -- enough margin that a single
# missed beat (GC pause, a brief Redis blip) can't false-positive a live
# task as dead, while still catching a real crash in ~2 min instead of 30.
_LOCK_RENEW_INTERVAL_SECONDS = 30.0

# 4x worker.py's default 30s renewal interval -- enough margin that a single
# missed beat (GC pause, a brief Redis blip) can't false-positive a live task
# as dead, while still catching a real crash in ~2 min instead of 30.
SCRAPE_LOCK_TTL_SECONDS = 120

# The started-at marker is informational only (elapsed_seconds' ground truth,
# see below) -- a long TTL is just a leak guard for the rare case a process
# dies before ever calling release(); it plays no role in the actual mutex.
_STARTED_AT_TTL_SECONDS = 24 * 60 * 60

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


def _started_at_key(master_university_id: str, kind: str) -> str:
    return f"{kind}_lock_started:{master_university_id}"


async def acquire(
    redis: Redis, master_university_id: str, task_id: str, kind: str = "scrape"
) -> bool:
    """Take the lock for this university; False if a run is already in flight."""
    got_it = bool(
        await redis.set(
            _key(master_university_id, kind), task_id, nx=True, ex=SCRAPE_LOCK_TTL_SECONDS
        )
    )
    if got_it:
        # unconditional overwrite is safe: got_it==True means we just proved
        # no one else holds the real lock right now, so any leftover value
        # here is stale from a run that's already gone
        await redis.set(
            _started_at_key(master_university_id, kind),
            str(int(time.time())),
            ex=_STARTED_AT_TTL_SECONDS,
        )
    return got_it


async def holder(redis: Redis, master_university_id: str, kind: str = "scrape") -> str | None:
    """Task id currently holding the lock, or None."""
    value = await redis.get(_key(master_university_id, kind))
    if value is None:
        return None
    return value.decode() if isinstance(value, bytes) else str(value)


async def elapsed_seconds(
    redis: Redis, master_university_id: str, kind: str = "scrape"
) -> int | None:
    """How long the lock has actually been held, or None if it isn't held.

    Tracked via a separate started-at timestamp set once on acquire, NOT
    derived from the lock's own remaining TTL -- renew() (see worker.py) keeps
    re-arming that TTL for a still-running task, so the TTL alone no longer
    reflects how long ago the run actually started (it used to, before the
    renewal heartbeat existed). Real UX use: a 409 can tell the user how long
    the in-flight run has been going, not just that one exists (2026-08-05 --
    a bare 409 gave zero indication of whether this is 10 seconds or 25
    minutes along).
    """
    if await redis.get(_key(master_university_id, kind)) is None:
        return None
    started = await redis.get(_started_at_key(master_university_id, kind))
    if started is None:  # shouldn't happen in practice; be defensive anyway
        return None
    started_ts = int(started.decode() if isinstance(started, bytes) else started)
    return max(0, int(time.time()) - started_ts)


async def release(
    redis: Redis, master_university_id: str, task_id: str, kind: str = "scrape"
) -> None:
    """Release the lock (and its started-at marker), but only if this task still owns it."""
    released = await redis.eval(_RELEASE_IF_OWNER, 1, _key(master_university_id, kind), task_id)
    if released:
        await redis.delete(_started_at_key(master_university_id, kind))


# compare-and-expire: only the run that owns the lock may renew it, so a task
# that already lost its lock (stolen after a false-dead verdict, or simply
# expired) can't resurrect it out from under whoever holds it now
_RENEW_IF_OWNER = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], ARGV[2])
end
return 0
"""


async def renew(
    redis: Redis, master_university_id: str, task_id: str, kind: str = "scrape"
) -> bool:
    """Heartbeat: re-arm the lock's TTL, but only if this task still owns it.

    Called periodically by a still-running task (see worker.py) so its own
    TTL never lapses no matter how long the real work takes -- only a task
    that stops calling this (process crashed/killed) is ever actually caught
    by SCRAPE_LOCK_TTL_SECONDS expiring.
    """
    return bool(
        await redis.eval(
            _RENEW_IF_OWNER,
            1,
            _key(master_university_id, kind),
            task_id,
            SCRAPE_LOCK_TTL_SECONDS,
        )
    )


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


async def renew_locks_periodically(
    redis: Redis, master_university_id: str, task_id: str, kinds: tuple[str, ...]
) -> None:
    """Background heartbeat for the lock(s) a task holds -- relocated here
    from worker.py (2026-10, for the autonomous pipeline agent) so a plain
    service module (app.services.pipeline_agent) can reuse it without
    importing app.worker (which would be a circular import: worker.py
    calls into pipeline_agent.py, not the other way around). Behavior is
    unchanged from the original worker.py._renew_locks_periodically --
    worker.py's own scrape/cutover/purge tasks now call this directly too.

    Runs concurrently with the real pipeline call; cancelled by the caller
    once that call returns or raises. A crashed process simply stops
    renewing -- the lock then expires on its own short TTL rather than
    needing this loop to notice anything."""
    while True:
        await asyncio.sleep(_LOCK_RENEW_INTERVAL_SECONDS)
        for kind in kinds:
            await renew(redis, master_university_id, task_id, kind=kind)
