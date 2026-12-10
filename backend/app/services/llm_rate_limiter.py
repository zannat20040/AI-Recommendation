"""Generic async sliding-window rate limiter, used by app/services/llm.py's
GeminiStructuredLLM to pace outbound Gemini calls below its free-tier
per-minute ceiling.
"""

import asyncio
import hashlib
import logging
import time
from collections import deque
from functools import lru_cache
from uuid import uuid4

import redis

from app.core.config import Settings

logger = logging.getLogger(__name__)


class AsyncSlidingWindowRateLimiter:
    """Waits until a real call slot is free, rather than rejecting -- this is
    outbound pacing (don't get 429'd by Gemini), not the inbound
    accept/reject rate_limit.py already does for public HTTP routes. A
    genuine sliding window (not a fixed-window reset), so it can't be gamed
    by clustering calls at a window boundary.

    Real incident (2026-08-05): CHUNK_TAGGING_CONCURRENCY=5 only bounded how
    many chunk-tagging calls ran SIMULTANEOUSLY, never how many happened per
    minute -- a single 71-chunk scrape (Aarhus University) fired 71 real
    Gemini calls within ~10 minutes via that semaphore alone and hit 429s.
    This class is the real fix: an actual calls-per-period budget.
    """

    def __init__(self, max_calls: int, period_seconds: float) -> None:
        self._max_calls = max_calls
        self._period = period_seconds
        self._lock = asyncio.Lock()
        self._call_times: deque[float] = deque()

    async def acquire(self) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                while self._call_times and now - self._call_times[0] >= self._period:
                    self._call_times.popleft()
                if len(self._call_times) < self._max_calls:
                    self._call_times.append(now)
                    return
                wait = self._period - (now - self._call_times[0])
            # Sleep outside the lock so other waiters can re-check the window
            # the moment it opens, instead of queueing strictly FIFO behind us.
            await asyncio.sleep(max(wait, 0.0))


# Headroom below the free tier's per-minute ceiling (Google doesn't publish
# an exact RPM for every free-tier model/tier combination; ~15 RPM is the
# common baseline across free-tier Gemini models). Raised from 12 to 14
# (2026-10, real user request to tighten this now that chunk_tagging.py's
# own batching (CHUNK_TAGGING_BATCH_SIZE=8) already cut real call volume
# ~8x -- 12 was headroom sized for a pre-batching world where a single
# scrape alone could burn the whole per-minute budget; batching already
# does most of the real work here, this is a smaller, safer second lever
# on top of it) -- 14 leaves only 1/min of slack below the documented ~15
# ceiling, intentionally thin: 2 is still enough room for the delta-check
# call (within the SAME scrape, sharing this exact limiter instance -- see
# below) to never itself get starved out by a saturated chunk-tagging
# budget. Do not raise this past 14 without first confirming the real
# free-tier ceiling for the exact model in use (settings.gemini_model) --
# going over it trades a smooth, paced wait for real 429s, which cost MORE
# time overall once RATE_LIMIT_BACKOFF_SECONDS retries kick in (app/
# services/llm.py), the opposite of what raising this is for.
#
# Shared at the adapter level (app/services/llm.py's GeminiStructuredLLM),
# not just inside chunk_tagging.py's semaphore -- delta-check, alumni
# extraction and matching all draw on the same real Gemini quota. With
# gemini_shared_rate_limit on, the API and Celery processes also share it
# through Redis (RedisSlidingWindowRateLimiter below).
GEMINI_CALLS_PER_MINUTE = 14
_gemini_rate_limiter = AsyncSlidingWindowRateLimiter(GEMINI_CALLS_PER_MINUTE, 60.0)


class KeyTurns:
    """Which API key to try, in what order. Keys take turns, so every key's budget
    is used (a full window makes a key wait, not fail, so trying one key until it
    fails never reaches the others). A key Google just refused goes to the back of
    the line for a while."""

    def __init__(self, count: int, rest_seconds: float = 60.0) -> None:
        self._count = count
        self._rest_seconds = rest_seconds
        self._next = 0
        self._resting_until = [0.0] * count
        self._day_done_until = [0.0] * count

    def order(self) -> list[int]:
        start = self._next
        self._next = (start + 1) % self._count
        now = time.monotonic()
        turn = [(start + step) % self._count for step in range(self._count)]
        return sorted(turn, key=lambda i: self._resting_until[i] > now)

    def rest(self, index: int) -> None:
        self._resting_until[index] = time.monotonic() + self._rest_seconds

    def day_done(self, index: int, seconds: float) -> None:
        """This key used up its DAILY quota: leave it alone until the quota resets."""
        self._day_done_until[index] = time.monotonic() + seconds

    def usable(self) -> list[int]:
        """order() without the keys that have no daily quota left."""
        now = time.monotonic()
        return [i for i in self.order() if self._day_done_until[i] <= now]


# Atomic in Redis: take a slot (returns 0) or say how many ms until one frees up.
# Redis' own clock is used, so processes never disagree about the time.
_TAKE_SLOT = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local period = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - period)
if redis.call('ZCARD', KEYS[1]) < tonumber(ARGV[1]) then
  redis.call('ZADD', KEYS[1], now, ARGV[3])
  redis.call('PEXPIRE', KEYS[1], period)
  return 0
end
local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
return math.max(1, tonumber(oldest[2]) + period - now)
"""


@lru_cache(maxsize=4)
def _redis_client(url: str) -> redis.Redis:
    # A sync client used from a worker thread: the async one is tied to one
    # event loop, and each Celery task runs in a new loop.
    return redis.Redis.from_url(url, socket_timeout=1.0, socket_connect_timeout=1.0)


class RedisSlidingWindowRateLimiter(AsyncSlidingWindowRateLimiter):
    """The same sliding window, counted in Redis so all processes share it.
    If Redis is unavailable it paces inside this process only, as before."""

    def __init__(self, url: str, name: str, max_calls: int, period_seconds: float) -> None:
        super().__init__(max_calls, period_seconds)
        self.name = name
        self._url = url

    def _take_slot_ms(self) -> int:
        return int(
            _redis_client(self._url).eval(
                _TAKE_SLOT,
                1,
                self.name,
                self._max_calls,
                int(self._period * 1000),
                uuid4().hex,
            )
        )

    async def acquire(self) -> None:
        while True:
            try:
                wait_ms = await asyncio.to_thread(self._take_slot_ms)
            except redis.RedisError as exc:
                logger.warning("shared rate limit unavailable (%s)", type(exc).__name__)
                await super().acquire()
                return
            if wait_ms == 0:
                return
            await asyncio.sleep(wait_ms / 1000)


def shared_gemini_limiter(
    settings: Settings, kind: str, api_key: str
) -> RedisSlidingWindowRateLimiter | None:
    """The shared budget of one API key, or None when sharing is turned off.
    `kind` separates text and embedding calls, which have separate quotas."""
    if not settings.gemini_shared_rate_limit:
        return None
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()[:16]
    return RedisSlidingWindowRateLimiter(
        settings.redis_url, f"gemini-rate:{kind}:{key_hash}", GEMINI_CALLS_PER_MINUTE, 60.0
    )
