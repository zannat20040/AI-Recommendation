"""Adapter and factory tests for the provider-agnostic structured LLM interface."""

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel

from app.core.config import Settings
from app.services.llm import (
    AnthropicStructuredLLM,
    GeminiStructuredLLM,
    LLMNotConfiguredError,
    LLMOutputError,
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


def test_factory_selects_gemini() -> None:
    llm = get_structured_llm(_settings(gemini_api_key="g-key"))
    assert isinstance(llm, GeminiStructuredLLM)
    assert llm.model == "gemini-2.5-flash"


def test_factory_selects_anthropic() -> None:
    llm = get_structured_llm(_settings(llm_provider="anthropic", anthropic_api_key="a-key"))
    assert isinstance(llm, AnthropicStructuredLLM)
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
        return self._response


class _FakeGeminiClient:
    response: _FakeGeminiResponse
    captured: dict[str, Any] = {}

    def __init__(self, api_key: str) -> None:
        type(self).captured["api_key"] = api_key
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
        return self._response


class _FakeAnthropic:
    response: _FakeAnthropicResponse
    captured: dict[str, Any] = {}

    def __init__(self, api_key: str) -> None:
        self.messages = _FakeAnthropicMessages(type(self).response, type(self).captured)


def _patch_anthropic(monkeypatch: pytest.MonkeyPatch, response: _FakeAnthropicResponse) -> dict:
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
