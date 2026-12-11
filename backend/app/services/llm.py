"""Provider-agnostic structured-output LLM interface.

Temporary abstraction while the delta check runs on a free Gemini key: the
pipeline depends only on StructuredLLM, so switching to the production model
later is a config change (LLM_PROVIDER) plus at most a new adapter here.

Every adapter must return output validated against the caller's Pydantic
schema via the provider's native structured-output feature — never raw text
parsing.

The generic sliding-window rate limiter that paces GeminiStructuredLLM's
calls lives in llm_rate_limiter.py; AsyncSlidingWindowRateLimiter,
GEMINI_CALLS_PER_MINUTE, and the shared _gemini_rate_limiter instance are
re-exported here since tests/conftest.py's session-wide rate-limit bypass
fixture patches _gemini_rate_limiter as this module's own attribute (the
same reason GeminiStructuredLLM.__init__'s bare-name reference to it must
also keep resolving here, not in llm_rate_limiter.py).
"""

import asyncio
import random
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Protocol, TypeVar

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel

from app.core.config import Settings
from app.services.llm_rate_limiter import (
    GEMINI_CALLS_PER_MINUTE as GEMINI_CALLS_PER_MINUTE,  # re-exported for tests
)
from app.services.llm_rate_limiter import (
    AsyncSlidingWindowRateLimiter,
    KeyTurns,
    _gemini_rate_limiter,
    shared_gemini_limiter,
)

T = TypeVar("T", bound=BaseModel)

# 429 = rate limit / quota, 503/504/529 = provider overloaded or timed out. Both are transient
# capacity errors worth the same backoff treatment (free Gemini keys hit both).
RATE_LIMIT_STATUS_CODES = {429, 503, 504, 529}
RATE_LIMIT_BACKOFF_SECONDS = (8.0, 25.0, 60.0)  # waits between the 4 total attempts
RATE_LIMIT_MAX_WAIT_SECONDS = 90.0

# Real gap (2026-10): with a multi-key deployment, RetryingStructuredLLM's 4
# attempts each retry the WHOLE RotatingStructuredLLM rotation (every key,
# tried once per attempt) -- a genuinely stalled call (not a fast 429, a
# slow/hung one, each eating its own full LLM_CALL_TIMEOUT_SECONDS) on every
# key, on every attempt, compounds to 4 x N_KEYS x 90s, which for 5 keys is
# ~30 minutes for ONE logical call -- with nothing above it bounding total
# request duration (confirmed: no FastAPI/Starlette deadline anywhere),
# directly contributing to the alumni bulk-upload-zip 504 investigated this
# session. This caps the WHOLE retry+rotation attempt, not any individual
# call (LLM_CALL_TIMEOUT_SECONDS/RATE_LIMIT_BACKOFF_SECONDS/rotation itself
# are unchanged) -- a deliberate outer ceiling, not a retuning of the
# existing, already-incident-driven backoff/rotation behavior.
TOTAL_CALL_DEADLINE_SECONDS = 180.0

# Real gap found 2026-10, investigating a real, recurring alumni extraction
# failure (same document failed 3 of 4 real upload attempts across
# different days): LLMOutputError (Gemini's response didn't parse against
# the schema) was never retried at all -- "schema/output failures are not
# transient" was the original assumption, but reproducing the EXACT same
# document/prompt against the SAME rotation moments later, on a different
# key, returned a perfectly valid, schema-conforming response (finish_reason
# STOP, clean JSON) -- proving the content was never the problem, just a
# one-off generation hiccup on whichever single attempt happened to run.
# Bounded and short on purpose: unlike a rate limit, there's no quota
# window to wait out, so a couple of quick extra attempts either fixes a
# real transient hiccup or confirms a genuinely bad response fast, never
# silently masking an actually-broken document behind an unbounded retry.
OUTPUT_ERROR_MAX_RETRIES = 2
OUTPUT_ERROR_RETRY_DELAY_SECONDS = 2.0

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


class LLMModelUnavailableError(Exception):
    """The provider says the configured model does not exist (any more) for this key.
    Not a page problem: every page would fail the same way, so a run must pause, not skip."""


class LLMDailyQuotaError(LLMRateLimitError):
    """Every API key has used up its DAILY quota. Waiting seconds will not help: the
    caller stops and tries again after the quota resets."""


_DAILY_QUOTA_PATTERN = re.compile(r"per.?day|daily", re.IGNORECASE)


def seconds_until_quota_reset(now: datetime | None = None) -> float:
    """Google's free-tier daily quota resets at midnight Pacific time. Worked out in UTC
    (no tz database needed): 08:00 UTC in winter, 07:00 UTC in summer (US DST,
    roughly 2nd Sunday of March to 1st Sunday of November)."""
    now = now or datetime.now(UTC)
    summer = 3 <= now.month <= 10  # close enough: an hour of slack only delays the retry
    hour = 7 if summer else 8
    reset = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if reset <= now:
        reset += timedelta(days=1)
    return (reset - now).total_seconds()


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
            if exc.code == 429 and _DAILY_QUOTA_PATTERN.search(f"{exc.message} {exc.details}"):
                raise LLMDailyQuotaError(
                    f"gemini daily quota used up ({exc.code} {exc.status}): {exc.message}"
                ) from exc
            if exc.code == 404:
                raise LLMModelUnavailableError(
                    f"model {self.model} is not available: {exc.message}"
                ) from exc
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


class RetryingStructuredLLM:
    """Backoff-and-retry decorator for any StructuredLLM adapter.

    LLMRateLimitError gets the full backoff ladder (RATE_LIMIT_BACKOFF_SECONDS,
    waits honour a server-provided retry hint when it exceeds the scheduled
    backoff step). LLMOutputError (2026-10, real incident: the same real
    document failed 3 of 4 real upload attempts, then parsed perfectly on
    a bare retry moments later -- proven a one-off generation hiccup, not a
    content problem) gets its own short, separate retry budget
    (OUTPUT_ERROR_MAX_RETRIES) -- independent of the rate-limit ladder, since
    there's no quota window to wait out here, just a couple of quick extra
    attempts.
    """

    def __init__(
        self,
        inner: StructuredLLM,
        *,
        backoff: tuple[float, ...] = RATE_LIMIT_BACKOFF_SECONDS,
        max_wait: float = RATE_LIMIT_MAX_WAIT_SECONDS,
        deadline: float | None = None,
    ) -> None:
        self.inner = inner
        self._backoff = backoff
        self._max_wait = max_wait
        # None = the module default, read when the call runs (tests patch it)
        self._deadline_override = deadline

    @property
    def _deadline(self) -> float:
        return (
            self._deadline_override
            if self._deadline_override is not None
            else TOTAL_CALL_DEADLINE_SECONDS
        )

    @property
    def model(self) -> str:
        return self.inner.model

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        try:
            return await asyncio.wait_for(
                self._generate_with_retries(system=system, user=user, schema=schema),
                timeout=self._deadline,
            )
        except TimeoutError as exc:
            raise LLMRateLimitError(
                f"gemini call did not complete within the {self._deadline}s "
                "overall deadline (across every retry/key)"
            ) from exc

    async def _generate_with_retries(self, *, system: str, user: str, schema: type[T]) -> T:
        rate_limit_attempt = 0
        output_error_attempt = 0
        while True:
            try:
                return await self.inner.generate_structured(system=system, user=user, schema=schema)
            except LLMDailyQuotaError:
                raise  # no point waiting seconds for a quota that resets tomorrow
            except LLMRateLimitError as exc:
                if rate_limit_attempt >= len(self._backoff):
                    raise
                wait = min(
                    max(self._backoff[rate_limit_attempt], exc.retry_after or 0.0),
                    self._max_wait,
                )
                await asyncio.sleep(wait)
                rate_limit_attempt += 1
            except LLMOutputError:
                if output_error_attempt >= OUTPUT_ERROR_MAX_RETRIES:
                    raise
                await asyncio.sleep(OUTPUT_ERROR_RETRY_DELAY_SECONDS)
                output_error_attempt += 1


class RotatingStructuredLLM:
    """Wraps N GeminiStructuredLLM adapters, one per real API key, and
    spreads calls over them and moves on when one is rate-limited.
    Real motivation (2026-09-27): switching keys is far faster than
    waiting out a free-tier quota window, AND multiple keys give a real
    combined-throughput increase -- each key gets its OWN independent
    AsyncSlidingWindowRateLimiter instance (never the shared module-level
    _gemini_rate_limiter), so N keys really do mean ~N x the effective
    calls-per-minute budget, not just failover.

    Order of keys: see llm_rate_limiter.KeyTurns. Only single-adapter cases
    (get_structured_llm with one key) skip this wrapper, so a one-key deployment's
    behavior is byte-for-byte unchanged from before this existed.

    Wrapped by RetryingStructuredLLM exactly like a single adapter was --
    if every key is rate-limited within one call (tried each once here),
    that propagates as LLMRateLimitError and the outer backoff-and-retry
    takes over, trying the whole rotation again after a real wait.
    """

    def __init__(self, adapters: list[GeminiStructuredLLM]) -> None:
        if not adapters:
            raise ValueError("RotatingStructuredLLM needs at least one adapter")
        self._adapters = adapters
        self._turns = KeyTurns(len(adapters))

    @property
    def model(self) -> str:
        return self._adapters[0].model

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        last_exc: LLMRateLimitError | None = None
        tried = self._turns.usable()
        if not tried:
            raise LLMDailyQuotaError("every API key has used up its daily quota")
        daily = 0
        for index in tried:
            try:
                return await self._adapters[index].generate_structured(
                    system=system, user=user, schema=schema
                )
            except LLMDailyQuotaError as exc:
                last_exc = exc
                daily += 1
                self._turns.day_done(index, seconds_until_quota_reset())
            except LLMRateLimitError as exc:
                last_exc = exc
                self._turns.rest(index)
        assert last_exc is not None
        if daily == len(tried):  # every key we could try is out for the day
            raise LLMDailyQuotaError(str(last_exc))
        raise last_exc


def get_structured_llm(
    settings: Settings,
    *,
    model: str | None = None,
    backoff: tuple[float, ...] = RATE_LIMIT_BACKOFF_SECONDS,
    deadline: float | None = None,
) -> StructuredLLM:
    model = model or settings.gemini_model
    if settings.llm_provider == "gemini":
        keys = settings.gemini_api_key_list
        if not keys:
            raise LLMNotConfiguredError("GEMINI_API_KEY")
        if len(keys) == 1:
            # Single-key deployment -- unchanged from before rotation
            # existed: one adapter, the shared module-level rate limiter.
            limiter = shared_gemini_limiter(settings, "llm", keys[0])
            return RetryingStructuredLLM(
                GeminiStructuredLLM(keys[0], model, rate_limiter=limiter),
                backoff=backoff,
                deadline=deadline,
            )
        adapters = [
            GeminiStructuredLLM(
                key,
                model,
                rate_limiter=shared_gemini_limiter(settings, "llm", key)
                or AsyncSlidingWindowRateLimiter(GEMINI_CALLS_PER_MINUTE, 60.0),
            )
            for key in keys
        ]
        return RetryingStructuredLLM(
            RotatingStructuredLLM(adapters), backoff=backoff, deadline=deadline
        )
    raise ValueError(f"unknown llm_provider: {settings.llm_provider!r}")


_shared_llm_cache: dict[tuple[str, str, tuple[str, ...]], StructuredLLM] = {}
_shared_llm_lock = threading.Lock()


def get_shared_structured_llm(settings: Settings) -> StructuredLLM:
    """Same as get_structured_llm, but builds the client once per process and
    reuses it. Constructing genai.Client measured ~9s on every call in a real
    matching run (2026-12-06), paid on every request when built per call. The
    cache key is the provider, model and key list, so a changed config builds
    a fresh client. Nothing is cached when get_structured_llm raises. The first call
    blocks for seconds, so async code calls this through asyncio.to_thread."""
    key = (settings.llm_provider, settings.gemini_model, tuple(settings.gemini_api_key_list))
    llm = _shared_llm_cache.get(key)
    if llm is None:
        with _shared_llm_lock:  # two callers at once wait for one build, not two
            llm = _shared_llm_cache.get(key)
            if llm is None:
                llm = get_structured_llm(settings)
                _shared_llm_cache[key] = llm
    return llm


class PacedStructuredLLM:
    """One call at a time with a random 6-10 s gap between calls (set in Settings), so a
    run of hundreds of pages never bursts. Calls are never made in parallel."""

    def __init__(self, inner: StructuredLLM, min_gap: float, max_gap: float) -> None:
        self.inner = inner
        self._min_gap = min_gap
        self._max_gap = max(max_gap, min_gap)
        self._lock = asyncio.Lock()
        self._next_at = 0.0

    @property
    def model(self) -> str:
        return self.inner.model

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        async with self._lock:
            wait = self._next_at - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                return await self.inner.generate_structured(system=system, user=user, schema=schema)
            finally:
                self._next_at = time.monotonic() + random.uniform(self._min_gap, self._max_gap)


def get_course_refresh_llm(settings: Settings) -> StructuredLLM:
    """The model for course/page reading: its own model, paced, and a patient 30-60 s wait
    after a 429 (instead of giving up fast)."""
    return PacedStructuredLLM(
        get_structured_llm(
            settings,
            model=settings.course_refresh_model,
            backoff=(30.0, 45.0, 60.0),
            deadline=420.0,
        ),
        settings.course_refresh_gap_min_seconds,
        settings.course_refresh_gap_max_seconds,
    )
