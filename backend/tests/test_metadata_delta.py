import asyncio
from typing import Any

from pydantic import BaseModel

from app.services.metadata_delta import (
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


class _FakeLLM:
    model = "fake-model"

    def __init__(self, result: ExtractedUniversityMetadata) -> None:
        self._result = result
        self.captured: dict[str, Any] = {}

    async def generate_structured(
        self, *, system: str, user: str, schema: type[BaseModel]
    ) -> BaseModel:
        self.captured = {"system": system, "user": user, "schema": schema}
        return self._result


def test_extract_metadata_requests_schema_validated_output() -> None:
    llm = _FakeLLM(ExtractedUniversityMetadata(min_ielts_required=6.5))

    extracted = asyncio.run(extract_metadata(llm, CURRENT, "IELTS 6.5 required."))

    assert extracted.min_ielts_required == 6.5
    assert llm.captured["schema"] is ExtractedUniversityMetadata
    assert "IELTS 6.5 required." in llm.captured["user"]
    assert "Current stored metadata" in llm.captured["user"]
    assert "Never guess" in llm.captured["system"]
