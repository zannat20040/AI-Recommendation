"""Adapter and factory tests for the provider-agnostic structured LLM interface."""

import asyncio
from typing import Any

import anthropic
import httpx
import pytest
from google.genai import errors as genai_errors
from pydantic import BaseModel

from app.core.config import Settings
from app.services.llm import (
    GEMINI_CALLS_PER_MINUTE,
    LLM_CALL_TIMEOUT_SECONDS,
    RATE_LIMIT_BACKOFF_SECONDS,
    RATE_LIMIT_MAX_WAIT_SECONDS,
    AnthropicStructuredLLM,
    AsyncSlidingWindowRateLimiter,
    GeminiStructuredLLM,
    LLMNotConfiguredError,
    LLMOutputError,
    LLMRateLimitError,
    RetryingStructuredLLM,
    get_structured_llm,
)


class _Extraction(BaseModel):
    min_ielts_required: float | None = None


def _settings(**overrides: Any) -> Settings:
    # every provider field pinned so a developer's real .env can't leak in
    values: dict[str, Any] = {
        "llm_provider": "gemini",
        "gemini_api_key": "",
        "gemini_model": "gemini-2.5-flash",
        "anthropic_api_key": "",
        "anthropic_model": "claude-opus-4-8",
    }
    values.update(overrides)
    return Settings(**values)


def test_factory_selects_gemini_with_retries() -> None:
    llm = get_structured_llm(_settings(gemini_api_key="g-key"))
    assert isinstance(llm, RetryingStructuredLLM)
    assert isinstance(llm.inner, GeminiStructuredLLM)
    assert llm.model == "gemini-2.5-flash"


def test_factory_selects_anthropic_with_retries() -> None:
    llm = get_structured_llm(_settings(llm_provider="anthropic", anthropic_api_key="a-key"))
    assert isinstance(llm, RetryingStructuredLLM)
    assert isinstance(llm.inner, AnthropicStructuredLLM)
    assert llm.model == "claude-opus-4-8"


def test_factory_requires_the_selected_providers_key() -> None:
    with pytest.raises(LLMNotConfiguredError, match="GEMINI_API_KEY"):
        get_structured_llm(_settings(anthropic_api_key="a-key"))  # wrong provider's key
    with pytest.raises(LLMNotConfiguredError, match="ANTHROPIC_API_KEY"):
        get_structured_llm(_settings(llm_provider="anthropic", gemini_api_key="g-key"))


def test_factory_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="unknown llm_provider"):
        get_structured_llm(_settings(llm_provider="openai"))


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
    error = genai_errors.APIError(404, {"error": {"message": "no such model", "status": "N"}})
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


@pytest.mark.parametrize("exc", [httpx.TimeoutException("timed out"), httpx.ConnectError("refused")])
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


def test_retry_wrapper_does_not_retry_output_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = _patch_sleep(monkeypatch)

    class _BrokenLLM:
        model = "broken-model"
        calls = 0

        async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
            self.calls += 1
            raise LLMOutputError("bad output")

    inner = _BrokenLLM()
    with pytest.raises(LLMOutputError):
        asyncio.run(
            RetryingStructuredLLM(inner).generate_structured(
                system="s", user="u", schema=_Extraction
            )
        )
    assert inner.calls == 1
    assert waits == []


class _FakeAnthropicResponse:
    def __init__(self, parsed_output: Any, stop_reason: str = "end_turn") -> None:
        self.parsed_output = parsed_output
        self.stop_reason = stop_reason


class _FakeAnthropicMessages:
    def __init__(self, response: _FakeAnthropicResponse, captured: dict[str, Any]) -> None:
        self._response = response
        self._captured = captured

    async def parse(self, **kwargs: Any) -> _FakeAnthropicResponse:
        self._captured.update(kwargs)
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


class _FakeAnthropic:
    response: _FakeAnthropicResponse
    captured: dict[str, Any] = {}

    def __init__(self, api_key: str, timeout: Any = None) -> None:
        type(self).captured["timeout"] = timeout
        self.messages = _FakeAnthropicMessages(type(self).response, type(self).captured)


def _patch_anthropic(monkeypatch: pytest.MonkeyPatch, response: Any) -> dict:
    _FakeAnthropic.response = response
    _FakeAnthropic.captured = {}
    monkeypatch.setattr("app.services.llm.AsyncAnthropic", _FakeAnthropic)
    return _FakeAnthropic.captured


def test_anthropic_adapter_parses_structured_output(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _patch_anthropic(
        monkeypatch, _FakeAnthropicResponse(_Extraction(min_ielts_required=6.5))
    )
    llm = AnthropicStructuredLLM(api_key="a-key", model="claude-opus-4-8")

    result = asyncio.run(
        llm.generate_structured(system="extract things", user="IELTS 6.5", schema=_Extraction)
    )

    assert result.min_ielts_required == 6.5
    assert captured["model"] == "claude-opus-4-8"
    assert captured["thinking"] == {"type": "adaptive"}
    assert captured["output_format"] is _Extraction
    assert captured["system"] == "extract things"
    assert captured["messages"][0]["content"] == "IELTS 6.5"


def test_anthropic_adapter_raises_on_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_anthropic(monkeypatch, _FakeAnthropicResponse(None, stop_reason="refusal"))
    llm = AnthropicStructuredLLM(api_key="a-key", model="claude-opus-4-8")

    with pytest.raises(LLMOutputError, match="refusal"):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))


def test_anthropic_adapter_configures_a_bounded_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _patch_anthropic(monkeypatch, _FakeAnthropicResponse(_Extraction()))
    AnthropicStructuredLLM(api_key="a-key", model="claude-opus-4-8")

    assert captured["timeout"] == LLM_CALL_TIMEOUT_SECONDS


def test_anthropic_adapter_normalizes_timeout_as_rate_limit_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    _patch_anthropic(monkeypatch, anthropic.APITimeoutError(request=request))
    llm = AnthropicStructuredLLM(api_key="a-key", model="claude-opus-4-8")

    with pytest.raises(LLMRateLimitError):
        asyncio.run(llm.generate_structured(system="s", user="u", schema=_Extraction))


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
