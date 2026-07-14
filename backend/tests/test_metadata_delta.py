import asyncio
from typing import Any

import pytest

from app.core.config import Settings
from app.services.metadata_delta import (
    DeltaCheckError,
    DeltaCheckNotConfiguredError,
    ExtractedUniversityMetadata,
    compute_metadata_delta,
    extract_metadata,
)

CURRENT = {
    "min_ielts_required": 6.0,
    "min_pte_required": 99,
    "min_cgpa_required": 3.0,
    "moi_allowed": False,
    "average_tuition_fee_annual_gbp": 14000,
    "scholarship_available": True,
    "max_study_gap_years": 2,
}


def test_delta_reports_only_stated_and_changed_fields() -> None:
    extracted = ExtractedUniversityMetadata(
        min_ielts_required=6.5,  # changed
        average_tuition_fee_annual_gbp=14000,  # stated but identical -> not a delta
        moi_allowed=True,  # changed
        # everything else not stated on the pages -> never in the delta
    )

    delta = compute_metadata_delta(CURRENT, extracted)

    assert delta == {
        "min_ielts_required": {"current": 6.0, "proposed": 6.5},
        "moi_allowed": {"current": False, "proposed": True},
    }


def test_delta_is_empty_when_nothing_was_extracted() -> None:
    assert compute_metadata_delta(CURRENT, ExtractedUniversityMetadata()) == {}


def test_delta_never_proposes_nulling_a_live_value() -> None:
    # None means "not stated", not "remove the current value"
    delta = compute_metadata_delta(CURRENT, ExtractedUniversityMetadata(min_ielts_required=None))
    assert "min_ielts_required" not in delta


class _FakeParsedResponse:
    def __init__(self, parsed_output: Any, stop_reason: str = "end_turn") -> None:
        self.parsed_output = parsed_output
        self.stop_reason = stop_reason


class _FakeMessages:
    def __init__(self, response: _FakeParsedResponse, captured: dict[str, Any]) -> None:
        self._response = response
        self._captured = captured

    async def parse(self, **kwargs: Any) -> _FakeParsedResponse:
        self._captured.update(kwargs)
        return self._response


class _FakeAnthropic:
    response: _FakeParsedResponse
    captured: dict[str, Any] = {}

    def __init__(self, api_key: str) -> None:
        self.messages = _FakeMessages(type(self).response, type(self).captured)


def _settings() -> Settings:
    return Settings(anthropic_api_key="test-key", anthropic_model="claude-opus-4-8")


def test_extract_metadata_parses_structured_output(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeAnthropic.response = _FakeParsedResponse(
        ExtractedUniversityMetadata(min_ielts_required=6.5)
    )
    _FakeAnthropic.captured = {}
    monkeypatch.setattr("app.services.metadata_delta.AsyncAnthropic", _FakeAnthropic)

    extracted = asyncio.run(extract_metadata(_settings(), CURRENT, "IELTS 6.5 required."))

    assert extracted.min_ielts_required == 6.5
    captured = _FakeAnthropic.captured
    assert captured["model"] == "claude-opus-4-8"
    assert captured["thinking"] == {"type": "adaptive"}
    assert captured["output_format"] is ExtractedUniversityMetadata
    assert "IELTS 6.5 required." in captured["messages"][0]["content"]
    assert "Current stored metadata" in captured["messages"][0]["content"]


def test_extract_metadata_requires_api_key() -> None:
    with pytest.raises(DeltaCheckNotConfiguredError):
        asyncio.run(extract_metadata(Settings(anthropic_api_key=""), CURRENT, "content"))


def test_extract_metadata_raises_on_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeAnthropic.response = _FakeParsedResponse(None, stop_reason="refusal")
    _FakeAnthropic.captured = {}
    monkeypatch.setattr("app.services.metadata_delta.AsyncAnthropic", _FakeAnthropic)

    with pytest.raises(DeltaCheckError, match="refusal"):
        asyncio.run(extract_metadata(_settings(), CURRENT, "content"))
