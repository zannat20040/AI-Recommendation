"""Generic async sliding-window rate limiter, used by app/services/llm.py's
GeminiStructuredLLM to pace outbound Gemini calls below its free-tier
per-minute ceiling.
"""

import asyncio
import time
from collections import deque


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
# not just inside chunk_tagging.py's CHUNK_TAGGING_CONCURRENCY semaphore --
# delta-check, alumni extraction, and matching's reasoning step all call
# get_structured_llm(settings) too and would otherwise draw against the
# same real Gemini quota unthrottled. Process-local only (not Redis-backed
# like rate_limit.py) -- the Celery worker runs a single `--pool=solo`
# process (sequential, not concurrent across tasks), so the cross-process
# case this doesn't cover is a live FastAPI request calling Gemini at the
# same moment a scrape task is mid-classification; a Redis-backed version
# would close that gap at the cost of real complexity this specific
# incident didn't need.
GEMINI_CALLS_PER_MINUTE = 14
_gemini_rate_limiter = AsyncSlidingWindowRateLimiter(GEMINI_CALLS_PER_MINUTE, 60.0)
