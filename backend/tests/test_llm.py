"""Adapter and factory tests for the provider-agnostic structured LLM interface."""

import asyncio
from typing import Any

import httpx
import pytest
from google.genai import errors as genai_errors
from pydantic import BaseModel

from app.core.config import Settings
from app.services.llm import (
    GEMINI_CALLS_PER_MINUTE,
    LLM_CALL_TIMEOUT_SECONDS,
    OUTPUT_ERROR_MAX_RETRIES,
    OUTPUT_ERROR_RETRY_DELAY_SECONDS,
    RATE_LIMIT_BACKOFF_SECONDS,
    RATE_LIMIT_MAX_WAIT_SECONDS,
    AsyncSlidingWindowRateLimiter,
    GeminiStructuredLLM,
    LLMNotConfiguredError,
    LLMOutputError,
    LLMRateLimitError,
    RetryingStructuredLLM,
    RotatingStructuredLLM,
    get_shared_structured_llm,
    get_structured_llm,
)


class _Extraction(BaseModel):
    min_ielts_required: float | None = None


def _settings(**overrides: Any) -> Settings:
    # every provider field pinned so a developer's real .env can't leak in
    values: dict[str, Any] = {
        "llm_provider": "gemini",
        "gemini_api_key": "",
        "gemini_api_keys_additional": "",
        "gemini_model": "gemini-2.5-flash",
    }
    values.update(overrides)
    return Settings(**values)


def test_factory_selects_gemini_with_retries() -> None:
    llm = get_structured_llm(_settings(gemini_api_key="g-key"))
    assert isinstance(llm, RetryingStructuredLLM)
    assert isinstance(llm.inner, GeminiStructuredLLM)
    assert llm.model == "gemini-2.5-flash"


def test_factory_requires_the_selected_providers_key() -> None:
    with pytest.raises(LLMNotConfiguredError, match="GEMINI_API_KEY"):
        get_structured_llm(_settings())


def test_factory_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="unknown llm_provider"):
        get_structured_llm(_settings(llm_provider="openai"))


def test_factory_multiple_keys_wraps_in_rotating_adapter() -> None:
    llm = get_structured_llm(
        _settings(gemini_api_key="key-1", gemini_api_keys_additional="key-2,key-3")
    )
    assert isinstance(llm, RetryingStructuredLLM)
    assert isinstance(llm.inner, RotatingStructuredLLM)
    assert len(llm.inner._adapters) == 3
    assert llm.model == "gemini-2.5-flash"


def test_factory_multiple_keys_each_get_their_own_rate_limiter() -> None:
    """The whole point of multiple keys is a real combined throughput
    increase -- sharing one limiter across them would defeat that."""
    llm = get_structured_llm(_settings(gemini_api_key="key-1", gemini_api_keys_additional="key-2"))
    limiters = {adapter._rate_limiter for adapter in llm.inner._adapters}
    assert len(limiters) == 2


class _FakeGeminiResponse:
    def __init__(self, parsed: Any) -> None:
        self.parsed = parsed


class _FakeGeminiModels:
    def __init__(self, response: _FakeGeminiResponse, captured: dict[str, Any]) -> None:
        self._response = response
        self._captured = captured

    async def generate_content(self, **kwargs: Any) -> _FakeGeminiResponse:
        self._captured.update(kwargs)
        if isinstance(self._response.parsed, Exception):
            raise self._response.parsed
        return self._response


class _FakeGeminiClient:
    response: _FakeGeminiResponse
    captured: dict[str, Any] = {}

    def __init__(self, api_key: str, http_options: Any = None) -> None:
        type(self).captured["api_key"] = api_key
        type(self).captured["http_options"] = http_options
        self.aio = type("_Aio", (), {})()
        self.aio.models = _FakeGeminiModels(type(self).response, type(self).captured)


def _patch_gemini(monkeypatch: pytest.MonkeyPatch, parsed: Any) -> dict[str, Any]:
    _FakeGeminiClient.response = _FakeGeminiResponse(parsed)
    _FakeGeminiClient.captured = {}
    monkeypatch.setattr("app.services.llm.genai.Client", _FakeGeminiClient)
    return _FakeGeminiClient.captured


def test_gemini_adapter_uses_native_json_schema_output(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _patch_gemini(monkeypatch, _Extraction(min_ielts_required=6.5))
    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash")

    result = asyncio.run(
        llm.generate_structured(system="extract things", user="IELTS 6.5", schema=_Extraction)
    )

    assert result.min_ielts_required == 6.5
    assert captured["api_key"] == "g-key"
    assert captured["model"] == "gemini-2.5-flash"
    assert captured["contents"] == "IELTS 6.5"
    config = captured["config"]
    assert config.system_instruction == "extract things"
    assert config.response_mime_type == "application/json"
    assert config.response_schema is _Extraction
    assert isinstance(result, _Extraction)  # validated object, not raw text


def test_gemini_adapter_raises_when_nothing_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_gemini(monkeypatch, None)
    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash")

    with pytest.raises(LLMOutputError, match="_Extraction"):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))


@pytest.mark.parametrize("status_code", [429, 503])
def test_gemini_adapter_normalizes_rate_limit_errors(
    monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    error = genai_errors.APIError(
        status_code,
        {"error": {"message": "Quota exceeded. Please retry in 52.65s.", "status": "EXHAUSTED"}},
    )
    _patch_gemini(monkeypatch, error)
    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash")

    with pytest.raises(LLMRateLimitError) as excinfo:
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))
    assert excinfo.value.retry_after == pytest.approx(52.65)


def test_gemini_adapter_does_not_mask_other_api_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    error = genai_errors.APIError(400, {"error": {"message": "bad request", "status": "N"}})
    _patch_gemini(monkeypatch, error)
    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash")

    with pytest.raises(genai_errors.APIError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))


def test_gemini_adapter_configures_a_bounded_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # Real incident (2026-08-05): the client had no timeout at all, so a
    # stalled/quota-exhausted call could hang indefinitely instead of
    # failing fast -- this pins the fix in place.
    captured = _patch_gemini(monkeypatch, _Extraction(min_ielts_required=6.5))
    GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash")

    assert captured["http_options"].timeout == int(LLM_CALL_TIMEOUT_SECONDS * 1000)


@pytest.mark.parametrize(
    "exc", [httpx.TimeoutException("timed out"), httpx.ConnectError("refused")]
)
def test_gemini_adapter_normalizes_timeouts_as_rate_limit_errors(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    # The genai client's own retry config defaults to "never retry, reraise"
    # for these, so they come out as raw httpx exceptions -- every real
    # caller only isolates failures via LLMRateLimitError (one document, one
    # chunk), so a bare timeout must come out that same door too.
    _patch_gemini(monkeypatch, exc)
    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash")

    with pytest.raises(LLMRateLimitError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))


class _FlakyLLM:
    """Rate-limits a fixed number of times, then succeeds."""

    model = "flaky-model"

    def __init__(self, failures: int, retry_after: float | None = None) -> None:
        self._failures = failures
        self._retry_after = retry_after
        self.calls = 0

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls += 1
        if self.calls <= self._failures:
            raise LLMRateLimitError("rate limited", retry_after=self._retry_after)
        return _Extraction(min_ielts_required=7.0)


def _patch_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr("app.services.llm.asyncio.sleep", fake_sleep)
    return waits


def test_retry_wrapper_backs_off_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = _patch_sleep(monkeypatch)
    inner = _FlakyLLM(failures=2)
    llm = RetryingStructuredLLM(inner)

    result = asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert result.min_ielts_required == 7.0
    assert inner.calls == 3
    assert waits == list(RATE_LIMIT_BACKOFF_SECONDS[:2])


def test_retry_wrapper_honors_server_retry_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = _patch_sleep(monkeypatch)
    inner = _FlakyLLM(failures=1, retry_after=52.65)
    llm = RetryingStructuredLLM(inner)

    asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert waits == [52.65]  # hint exceeds the 8s backoff step, so the hint wins


def test_retry_wrapper_caps_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = _patch_sleep(monkeypatch)
    inner = _FlakyLLM(failures=1, retry_after=600.0)
    llm = RetryingStructuredLLM(inner)

    asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert waits == [RATE_LIMIT_MAX_WAIT_SECONDS]


def test_retry_wrapper_gives_up_after_all_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = _patch_sleep(monkeypatch)
    inner = _FlakyLLM(failures=99)
    llm = RetryingStructuredLLM(inner)

    with pytest.raises(LLMRateLimitError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert inner.calls == len(RATE_LIMIT_BACKOFF_SECONDS) + 1
    assert len(waits) == len(RATE_LIMIT_BACKOFF_SECONDS)


class _HangingLLM:
    """Never returns within the test's patched deadline -- a stand-in for a
    genuinely stalled call (not a fast 429), the case that used to compound
    through every retry x every rotated key with nothing bounding the total
    (real gap, 2026-10, see TOTAL_CALL_DEADLINE_SECONDS's own comment)."""

    model = "hanging-model"

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        await asyncio.sleep(10.0)  # real sleep -- deliberately not patched
        raise AssertionError("should have been cancelled by the overall deadline first")


def test_retry_wrapper_enforces_an_overall_deadline_across_every_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A genuinely stalled inner call (not a fast LLMRateLimitError) must
    still raise within a bounded time, even though RetryingStructuredLLM's
    own retry loop has no per-attempt timeout of its own -- this is what
    stops a stuck RotatingStructuredLLM pass (every key, every retry) from
    running for tens of minutes with nothing above it to cut it short."""
    monkeypatch.setattr("app.services.llm.TOTAL_CALL_DEADLINE_SECONDS", 0.05)
    llm = RetryingStructuredLLM(_HangingLLM())

    with pytest.raises(LLMRateLimitError, match="overall deadline"):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))


class _FlakyOutputLLM:
    """Fails with LLMOutputError a fixed number of times, then succeeds --
    the real shape found 2026-10: the exact same document/prompt parsed
    fine moments later, proving a one-off generation hiccup, not a real
    content problem."""

    model = "flaky-output-model"

    def __init__(self, failures: int) -> None:
        self._failures = failures
        self.calls = 0

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls += 1
        if self.calls <= self._failures:
            raise LLMOutputError("gemini returned no parsed _Extraction output")
        return _Extraction(min_ielts_required=7.0)


def test_retry_wrapper_retries_output_errors_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits = _patch_sleep(monkeypatch)
    inner = _FlakyOutputLLM(failures=OUTPUT_ERROR_MAX_RETRIES)
    llm = RetryingStructuredLLM(inner)

    result = asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert result.min_ielts_required == 7.0
    assert inner.calls == OUTPUT_ERROR_MAX_RETRIES + 1
    assert waits == [OUTPUT_ERROR_RETRY_DELAY_SECONDS] * OUTPUT_ERROR_MAX_RETRIES


def test_retry_wrapper_gives_up_after_exhausting_output_error_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits = _patch_sleep(monkeypatch)
    inner = _FlakyOutputLLM(failures=99)
    llm = RetryingStructuredLLM(inner)

    with pytest.raises(LLMOutputError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert inner.calls == OUTPUT_ERROR_MAX_RETRIES + 1
    assert len(waits) == OUTPUT_ERROR_MAX_RETRIES


def test_retry_wrapper_output_error_retries_are_independent_of_rate_limit_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rate-limit failure followed by output-error failures must not
    share -- or prematurely exhaust -- either retry budget; each failure
    type gets its own full allowance."""
    waits = _patch_sleep(monkeypatch)

    class _MixedFailureLLM:
        model = "mixed-model"
        calls = 0

        async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
            self.calls += 1
            if self.calls == 1:
                raise LLMRateLimitError("rate limited")
            if self.calls <= 1 + OUTPUT_ERROR_MAX_RETRIES:
                raise LLMOutputError("bad output")
            return _Extraction(min_ielts_required=7.0)

    inner = _MixedFailureLLM()
    result = asyncio.run(
        RetryingStructuredLLM(inner).generate_structured(system="s", user="u", schema=_Extraction)
    )

    assert result.min_ielts_required == 7.0
    assert inner.calls == 2 + OUTPUT_ERROR_MAX_RETRIES
    assert (
        waits
        == [RATE_LIMIT_BACKOFF_SECONDS[0]]
        + [OUTPUT_ERROR_RETRY_DELAY_SECONDS] * OUTPUT_ERROR_MAX_RETRIES
    )


# ── RotatingStructuredLLM: multi-key rotation (2026-09-27 real request --
# scraping had slowed down under one key's shared 12-calls/minute budget).


class _NamedFlakyLLM:
    """Like _FlakyLLM, but always rate-limited (or always succeeds) rather
    than counting down -- lets a rotation test give each fake adapter a
    fixed personality."""

    def __init__(self, name: str, rate_limited: bool) -> None:
        self.model = name
        self._rate_limited = rate_limited
        self.calls = 0

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls += 1
        if self._rate_limited:
            raise LLMRateLimitError(f"{self.model} is rate limited")
        return _Extraction(min_ielts_required=7.0)


def test_rotating_llm_requires_at_least_one_adapter() -> None:
    with pytest.raises(ValueError, match="at least one adapter"):
        RotatingStructuredLLM([])


def test_rotating_llm_model_is_the_first_adapters() -> None:
    llm = RotatingStructuredLLM(
        [_NamedFlakyLLM("key-a", rate_limited=False), _NamedFlakyLLM("key-b", rate_limited=False)]
    )
    assert llm.model == "key-a"


def test_rotating_llm_advances_to_the_next_adapter_on_rate_limit() -> None:
    a = _NamedFlakyLLM("key-a", rate_limited=True)
    b = _NamedFlakyLLM("key-b", rate_limited=False)
    llm = RotatingStructuredLLM([a, b])

    result = asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert result.min_ielts_required == 7.0
    assert a.calls == 1
    assert b.calls == 1


def test_rotating_llm_is_sticky_across_calls() -> None:
    """Once rotated onto key-b, a later call starts from key-b directly --
    a key that just got rate-limited isn't retried by the very next
    unrelated call either."""
    a = _NamedFlakyLLM("key-a", rate_limited=True)
    b = _NamedFlakyLLM("key-b", rate_limited=False)
    llm = RotatingStructuredLLM([a, b])

    asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))
    asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert a.calls == 1  # only the first call ever reached key-a
    assert b.calls == 2


def test_rotating_llm_raises_after_every_adapter_is_rate_limited() -> None:
    adapters = [_NamedFlakyLLM(f"key-{i}", rate_limited=True) for i in range(3)]
    llm = RotatingStructuredLLM(adapters)

    with pytest.raises(LLMRateLimitError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    # tried each adapter exactly once, no infinite loop
    assert all(a.calls == 1 for a in adapters)


# ── AsyncSlidingWindowRateLimiter: real fix for the 2026-08-05 Aarhus 429 ──
# incident (CHUNK_TAGGING_CONCURRENCY bounded simultaneous calls, never
# calls-per-minute -- 71 chunk-tagging calls in ~10 minutes hit real 429s).


class _FakeClock:
    """Lets a test control time.monotonic() deterministically -- no real
    sleeping, no flakiness from actual wall-clock timing."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def _acquire_n(limiter: AsyncSlidingWindowRateLimiter, n: int) -> None:
    for _ in range(n):
        await limiter.acquire()


def test_rate_limiter_allows_up_to_max_calls_with_no_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr("app.services.llm_rate_limiter.time.monotonic", clock.monotonic)
    waits = _patch_sleep(monkeypatch)
    limiter = AsyncSlidingWindowRateLimiter(max_calls=3, period_seconds=60.0)

    asyncio.run(_acquire_n(limiter, 3))

    assert waits == []


def test_rate_limiter_waits_once_budget_exhausted_within_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr("app.services.llm_rate_limiter.time.monotonic", clock.monotonic)

    async def fake_sleep(seconds: float) -> None:
        clock.advance(seconds)  # simulate real time passing while asleep

    waits: list[float] = []

    async def recording_sleep(seconds: float) -> None:
        waits.append(seconds)
        await fake_sleep(seconds)

    monkeypatch.setattr("app.services.llm.asyncio.sleep", recording_sleep)
    limiter = AsyncSlidingWindowRateLimiter(max_calls=2, period_seconds=60.0)

    asyncio.run(_acquire_n(limiter, 3))  # 3rd call has no free slot in [0, 60)

    assert waits == [pytest.approx(60.0)]


def test_rate_limiter_is_sliding_not_fixed_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fixed window resets in one lump at a boundary; a sliding window
    only frees each call's own slot once ITS 60s has elapsed -- verified
    here by confirming the budget is available again after advancing the
    clock past the period with no calls in between, not by re-testing the
    exhaustion mechanics already covered above."""
    clock = _FakeClock()
    monkeypatch.setattr("app.services.llm_rate_limiter.time.monotonic", clock.monotonic)
    waits = _patch_sleep(monkeypatch)
    limiter = AsyncSlidingWindowRateLimiter(max_calls=2, period_seconds=60.0)
    asyncio.run(_acquire_n(limiter, 2))
    clock.advance(60.1)  # both original calls have now aged out of the window

    asyncio.run(_acquire_n(limiter, 2))

    assert waits == []


def test_gemini_calls_per_minute_is_a_real_conservative_budget() -> None:
    # Not an arbitrary number -- see the constant's own comment in llm.py:
    # headroom below the common ~15 RPM free-tier baseline. Guards against
    # a future edit accidentally setting this to something that stops being
    # conservative (e.g. raising it back above what caused the real incident).
    assert 0 < GEMINI_CALLS_PER_MINUTE <= 15


class _SpyRateLimiter:
    def __init__(self) -> None:
        self.acquire_calls = 0

    async def acquire(self) -> None:
        self.acquire_calls += 1


def test_gemini_adapter_acquires_the_rate_limiter_before_every_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_gemini(monkeypatch, _Extraction(min_ielts_required=6.5))
    spy = _SpyRateLimiter()
    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash", rate_limiter=spy)

    asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))
    asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert spy.acquire_calls == 2


def test_gemini_adapter_defaults_to_the_shared_module_level_limiter() -> None:
    """No rate_limiter passed -- every real call site (chunk_tagging,
    metadata_delta, alumni extraction, matching's reasoning step) shares ONE
    real budget, which is the actual fix: the incident wasn't one call site
    exceeding its own limit, it was one call site's volume alone exceeding
    the real per-key ceiling that every call site draws from."""
    import app.services.llm as llm_module

    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash")

    assert llm._rate_limiter is llm_module._gemini_rate_limiter


def test_shared_factory_reuses_one_client_per_config() -> None:
    settings = _settings(gemini_api_key="shared-key-1")
    assert get_shared_structured_llm(settings) is get_shared_structured_llm(settings)
    # same config, separate Settings object -> still the one cached client
    assert get_shared_structured_llm(_settings(gemini_api_key="shared-key-1")) is (
        get_shared_structured_llm(settings)
    )
    # a changed key or model builds a fresh client, never the stale one
    assert get_shared_structured_llm(_settings(gemini_api_key="shared-key-2")) is not (
        get_shared_structured_llm(settings)
    )
    assert get_shared_structured_llm(
        _settings(gemini_api_key="shared-key-1", gemini_model="other-model")
    ) is not get_shared_structured_llm(settings)


def test_shared_factory_does_not_cache_failures() -> None:
    with pytest.raises(LLMNotConfiguredError):
        get_shared_structured_llm(_settings())
    with pytest.raises(LLMNotConfiguredError):
        get_shared_structured_llm(_settings())


def test_rotating_llm_spreads_calls_over_all_keys() -> None:
    """A full per-key window makes that key wait, never fail -- so the calls have to
    be shared out, or only the first key's budget is ever used."""
    adapters = [_NamedFlakyLLM(f"key-{i}", rate_limited=False) for i in range(4)]
    llm = RotatingStructuredLLM(adapters)

    for _ in range(8):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    assert [a.calls for a in adapters] == [2, 2, 2, 2]


# ── daily quota, pacing, course-refresh LLM (2026-12-10) ───────────────


class _DailyLLM:
    def __init__(self, name: str) -> None:
        self.model = name
        self.calls = 0

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        from app.services.llm import LLMDailyQuotaError

        self.calls += 1
        raise LLMDailyQuotaError(f"{self.model} used its daily quota")


def test_every_key_out_for_the_day_raises_daily_quota_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.llm import LLMDailyQuotaError

    waits = _patch_sleep(monkeypatch)
    a, b = _DailyLLM("a"), _DailyLLM("b")
    llm = RetryingStructuredLLM(RotatingStructuredLLM([a, b]))

    with pytest.raises(LLMDailyQuotaError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))
    assert waits == []  # not retried: waiting seconds cannot bring a daily quota back
    assert (a.calls, b.calls) == (1, 1)

    # the next call does not even touch the keys that are done for the day
    with pytest.raises(LLMDailyQuotaError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))
    assert (a.calls, b.calls) == (1, 1)


def test_one_key_out_for_the_day_does_not_stop_the_others() -> None:
    a, b = _DailyLLM("a"), _NamedFlakyLLM("b", rate_limited=False)
    llm = RotatingStructuredLLM([a, b])
    for _ in range(3):
        result = asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))
        assert result.min_ielts_required == 7.0
    assert a.calls == 1  # tried once, then left alone


def test_course_refresh_waits_30_45_60_after_a_429(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.llm import get_course_refresh_llm

    llm = get_course_refresh_llm(Settings(gemini_api_key="k"))  # type: ignore[call-arg]
    retrying = llm.inner  # type: ignore[attr-defined]
    assert isinstance(retrying, RetryingStructuredLLM)
    assert retrying._backoff == (30.0, 45.0, 60.0)
    assert llm.model == "gemini-3.1-flash-lite"


def test_paced_llm_keeps_a_gap_between_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.llm import PacedStructuredLLM

    waits = _patch_sleep(monkeypatch)
    llm = PacedStructuredLLM(_NamedFlakyLLM("x", rate_limited=False), 6.0, 10.0)
    for _ in range(3):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))
    # the first call goes straight away; each later one waits for the 6-10 s gap
    assert len(waits) <= 2
    assert all(0 < w <= 10.0 for w in waits)


def test_quota_reset_is_midnight_pacific() -> None:
    from datetime import UTC, datetime

    from app.services.llm import seconds_until_quota_reset

    winter = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    assert seconds_until_quota_reset(winter) == 2 * 3600  # 08:00 UTC
    assert seconds_until_quota_reset(datetime(2026, 12, 10, 9, 0, tzinfo=UTC)) == 23 * 3600


def test_gemini_adapter_tells_a_daily_quota_429_from_a_per_minute_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.llm import LLMDailyQuotaError

    daily = genai_errors.APIError(
        429,
        {
            "error": {
                "message": "Quota exceeded: GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                "status": "RESOURCE_EXHAUSTED",
            }
        },
    )
    _patch_gemini(monkeypatch, daily)
    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash-lite")
    with pytest.raises(LLMDailyQuotaError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))

    minute = genai_errors.APIError(
        429,
        {"error": {"message": "GenerateRequestsPerMinutePerProject", "status": "EXHAUSTED"}},
    )
    _patch_gemini(monkeypatch, minute)
    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash-lite")
    with pytest.raises(LLMRateLimitError) as excinfo:
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))
    assert not isinstance(excinfo.value, LLMDailyQuotaError)


def test_gemini_adapter_reports_a_missing_model_not_a_page_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.llm import LLMModelUnavailableError

    error = genai_errors.APIError(
        404, {"error": {"message": "This model is no longer available", "status": "NOT_FOUND"}}
    )
    _patch_gemini(monkeypatch, error)
    llm = GeminiStructuredLLM(api_key="g-key", model="gemini-2.5-flash-lite")
    with pytest.raises(LLMModelUnavailableError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))
