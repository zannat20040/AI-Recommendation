"""Provider-agnostic structured-output LLM interface.

Temporary abstraction while the delta check runs on a free Gemini key: the
pipeline depends only on StructuredLLM, so switching to the production model
later is a config change (LLM_PROVIDER) plus at most a new adapter here.

Every adapter must return output validated against the caller's Pydantic
schema via the provider's native structured-output feature — never raw text
parsing.
"""

import asyncio
import re
import time
from collections import deque
from typing import Protocol, TypeVar

import anthropic
import httpx
from anthropic import AsyncAnthropic
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel

from app.core.config import Settings

T = TypeVar("T", bound=BaseModel)

# 429 = rate limit / quota, 503/529 = provider overloaded. Both are transient
# capacity errors worth the same backoff treatment (free Gemini keys hit both).
RATE_LIMIT_STATUS_CODES = {429, 503, 529}
RATE_LIMIT_BACKOFF_SECONDS = (8.0, 25.0, 60.0)  # waits between the 4 total attempts
RATE_LIMIT_MAX_WAIT_SECONDS = 90.0

# Real incident (2026-08-05): neither provider client had an explicit
# timeout, so a stalled/quota-exhausted call could hang indefinitely instead
# of raising a catchable error -- a scrape task stuck like that blocks the
# solo-pool Celery worker from ever answering `inspect()`, which is exactly
# the condition scrape_lock.task_is_alive() treats as "still alive" (silence
# is never death, by design) -- so the only way out was the 30-minute lock
# TTL. Bounding the call itself is the real fix: a hung call now fails fast
# and cleanly, the task reaches a terminal state, and the existing
# stale-lock takeover logic can actually do its job.
LLM_CALL_TIMEOUT_SECONDS = 90.0

_RETRY_AFTER_PATTERN = re.compile(r"retry in ([\d.]+)\s*s", re.IGNORECASE)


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


# Conservative headroom below the free tier's per-minute ceiling (Google
# doesn't publish an exact RPM for every free-tier model/tier combination;
# ~15 RPM is the common baseline across free-tier Gemini models). 12/min
# leaves room for the delta-check call and any other concurrent Gemini
# consumer (alumni extraction, matching's reasoning step) sharing this same
# key, without needing to coordinate an exact shared budget across them.
#
# Shared at the adapter level (below), not just inside chunk_tagging.py's
# CHUNK_TAGGING_CONCURRENCY semaphore -- delta-check, alumni extraction, and
# matching's reasoning step all call get_structured_llm(settings) too and
# would otherwise draw against the same real Gemini quota unthrottled.
# Process-local only (not Redis-backed like rate_limit.py) -- the Celery
# worker runs a single `--pool=solo` process (sequential, not concurrent
# across tasks), so the cross-process case this doesn't cover is a live
# FastAPI request calling Gemini at the same moment a scrape task is
# mid-classification; a Redis-backed version would close that gap at the
# cost of real complexity this specific incident didn't need.
GEMINI_CALLS_PER_MINUTE = 12
_gemini_rate_limiter = AsyncSlidingWindowRateLimiter(GEMINI_CALLS_PER_MINUTE, 60.0)


class LLMNotConfiguredError(Exception):
    def __init__(self, env_var: str) -> None:
        super().__init__(f"{env_var} is not configured")


class LLMOutputError(Exception):
    """The provider returned no output conforming to the requested schema."""


class LLMRateLimitError(Exception):
    """The provider rejected the call as rate-limited or overloaded (429/503/529)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _parse_retry_after(message: str) -> float | None:
    match = _RETRY_AFTER_PATTERN.search(message)
    return float(match.group(1)) if match else None


class StructuredLLM(Protocol):
    model: str

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T: ...


class GeminiStructuredLLM:
    def __init__(
        self,
        api_key: str,
        model: str,
        rate_limiter: AsyncSlidingWindowRateLimiter | None = None,
    ) -> None:
        self.model = model
        self._client = genai.Client(
            api_key=api_key,
            http_options=genai_types.HttpOptions(
                timeout=int(LLM_CALL_TIMEOUT_SECONDS * 1000)  # HttpOptions.timeout is milliseconds
            ),
        )
        # Defaults to the module-level shared limiter (see its own comment
        # above) -- every real caller gets real cross-call-site pacing for
        # free. Overridable so tests can inject a fresh/unlimited instance
        # instead of sharing global state across the whole test session.
        self._rate_limiter = rate_limiter if rate_limiter is not None else _gemini_rate_limiter

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        await self._rate_limiter.acquire()
        try:
            response = await self._client.aio.models.generate_content(
                model=self.model,
                contents=user,
                config=genai_types.GenerateContentConfig(
                    system_instruction=system,
                    response_mime_type="application/json",
                    response_schema=schema,
                ),
            )
        except genai_errors.APIError as exc:
            if exc.code in RATE_LIMIT_STATUS_CODES:
                raise LLMRateLimitError(
                    f"gemini rate limited ({exc.code} {exc.status}): {exc.message}",
                    retry_after=_parse_retry_after(str(exc.message)),
                ) from exc
            raise
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            # The genai client's own retry config defaults to "never retry,
            # reraise" for these -- they come out as raw httpx exceptions,
            # not genai_errors.APIError. Every real caller only catches
            # LLMRateLimitError for isolating one failure (one document, one
            # chunk) from the rest of a batch, so a bare timeout needs to
            # come out the same door: it's the same "transient, couldn't get
            # a real answer" shape as a 503/529, just discovered client-side
            # instead of server-side.
            raise LLMRateLimitError(f"gemini call timed out or failed to connect: {exc}") from exc
        parsed = response.parsed
        if not isinstance(parsed, schema):
            raise LLMOutputError(f"gemini returned no parsed {schema.__name__} output")
        return parsed


class AnthropicStructuredLLM:
    def __init__(self, api_key: str, model: str) -> None:
        self.model = model
        self._client = AsyncAnthropic(api_key=api_key, timeout=LLM_CALL_TIMEOUT_SECONDS)

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        try:
            response = await self._client.messages.parse(
                model=self.model,
                max_tokens=16000,
                thinking={"type": "adaptive"},
                system=system,
                messages=[{"role": "user", "content": user}],
                output_format=schema,
            )
        except anthropic.APIStatusError as exc:
            if exc.status_code in RATE_LIMIT_STATUS_CODES:
                raise LLMRateLimitError(
                    f"anthropic rate limited ({exc.status_code}): {exc.message}"
                ) from exc
            raise
        except anthropic.APITimeoutError as exc:
            # Same reasoning as GeminiStructuredLLM's httpx.TimeoutException
            # catch: callers only isolate failures via LLMRateLimitError, so
            # a bare timeout needs to surface the same way.
            raise LLMRateLimitError(f"anthropic call timed out: {exc}") from exc
        if response.stop_reason == "refusal" or response.parsed_output is None:
            raise LLMOutputError(f"anthropic produced no parsed output ({response.stop_reason})")
        return response.parsed_output


class RetryingStructuredLLM:
    """Backoff-and-retry decorator for any StructuredLLM adapter.

    Only LLMRateLimitError is retried — schema/output failures are not
    transient and must surface immediately. Waits honour a server-provided
    retry hint when it exceeds the scheduled backoff step.
    """

    def __init__(self, inner: StructuredLLM) -> None:
        self.inner = inner

    @property
    def model(self) -> str:
        return self.inner.model

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        for backoff in RATE_LIMIT_BACKOFF_SECONDS:
            try:
                return await self.inner.generate_structured(system=system, user=user, schema=schema)
            except LLMRateLimitError as exc:
                wait = min(max(backoff, exc.retry_after or 0.0), RATE_LIMIT_MAX_WAIT_SECONDS)
                await asyncio.sleep(wait)
        # final attempt: a rate limit here has exhausted every retry — propagate
        return await self.inner.generate_structured(system=system, user=user, schema=schema)


def get_structured_llm(settings: Settings) -> StructuredLLM:
    if settings.llm_provider == "gemini":
        if not settings.gemini_api_key:
            raise LLMNotConfiguredError("GEMINI_API_KEY")
        return RetryingStructuredLLM(
            GeminiStructuredLLM(settings.gemini_api_key, settings.gemini_model)
        )
    if settings.llm_provider == "anthropic":
        if not settings.anthropic_api_key:
            raise LLMNotConfiguredError("ANTHROPIC_API_KEY")
        return RetryingStructuredLLM(
            AnthropicStructuredLLM(settings.anthropic_api_key, settings.anthropic_model)
        )
    raise ValueError(f"unknown llm_provider: {settings.llm_provider!r}")
