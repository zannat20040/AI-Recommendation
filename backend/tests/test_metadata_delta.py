import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from app.services import metadata_delta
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


# ── field-level delta review ─────────────────────────────────


class _ReviewResult:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def mappings(self) -> "_ReviewResult":
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def one(self) -> Any:
        return self._rows[0]


class _ReviewEngine:
    """Fake engine for review_delta: newest-delta select + staged insert."""

    def __init__(self, newest: dict[str, Any] | None) -> None:
        self.newest = newest
        self.inserted: dict[str, Any] | None = None
        self.committed: list[bool] = []

    def begin(self) -> Any:
        engine = self

        class _Ctx:
            async def __aenter__(self) -> Any:
                class _Conn:
                    async def execute(self, stmt: Any, params: dict[str, Any]) -> _ReviewResult:
                        if stmt is metadata_delta._SELECT_NEWEST_DELTA_FOR_REVIEW:
                            rows = [engine.newest] if engine.newest else []
                            return _ReviewResult(rows)
                        if stmt is metadata_delta._INSERT_STAGED_DELTA:
                            engine.inserted = params
                            return _ReviewResult([SimpleNamespace(id=99)])
                        raise AssertionError(f"unexpected statement: {stmt}")

                return _Conn()

            async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                engine.committed.append(exc_type is None)

        return _Ctx()


_NEWEST = {
    "id": 45,
    "proposed_changes": {
        "average_tuition_fee_annual_gbp": {"current": None, "proposed": 15250},
        "min_ielts_required": {"current": 99.0, "proposed": 6.5},
        "scholarship_available": {"current": False, "proposed": True},
    },
    "model_used": "gemini-3.1-flash-lite",
    "error": None,
    "applied_at": None,
}


def test_review_stores_new_row_with_edited_and_rejected_fields() -> None:
    engine = _ReviewEngine(dict(_NEWEST))

    # edit tuition to 16000 (sent as string — must coerce), keep scholarship,
    # reject min_ielts_required by omitting it
    reviewed = asyncio.run(
        metadata_delta.review_delta(
            engine,  # type: ignore[arg-type]
            "uni-x",
            45,
            {"average_tuition_fee_annual_gbp": "16000", "scholarship_available": True},
        )
    )

    assert reviewed.id == 99
    assert reviewed.reviewed_from_id == 45
    assert reviewed.proposed_changes == {
        "average_tuition_fee_annual_gbp": {"current": None, "proposed": 16000},
        "scholarship_available": {"current": False, "proposed": True},
    }
    assert "min_ielts_required" not in reviewed.proposed_changes  # rejected
    assert reviewed.model_used.startswith("admin-review of #45 via gemini")
    stored = json.loads(engine.inserted["proposed_changes"])
    assert stored["average_tuition_fee_annual_gbp"]["proposed"] == 16000  # coerced int
    assert engine.inserted["error"] is None
    assert engine.committed == [True]


def test_review_rejecting_every_field_stores_an_empty_delta() -> None:
    engine = _ReviewEngine(dict(_NEWEST))

    reviewed = asyncio.run(
        metadata_delta.review_delta(engine, "uni-x", 45, {})  # type: ignore[arg-type]
    )

    assert reviewed.proposed_changes == {}
    assert json.loads(engine.inserted["proposed_changes"]) == {}


def test_review_rejects_fields_outside_the_delta() -> None:
    engine = _ReviewEngine(dict(_NEWEST))

    with pytest.raises(metadata_delta.DeltaReviewValidationError, match="max_study_gap_years"):
        asyncio.run(
            metadata_delta.review_delta(
                engine,  # type: ignore[arg-type]
                "uni-x",
                45,
                {"max_study_gap_years": 2},
            )
        )

    assert engine.inserted is None  # nothing stored


def test_review_rejects_uncoercible_values() -> None:
    engine = _ReviewEngine(dict(_NEWEST))

    with pytest.raises(
        metadata_delta.DeltaReviewValidationError, match="average_tuition_fee_annual_gbp"
    ):
        asyncio.run(
            metadata_delta.review_delta(
                engine,  # type: ignore[arg-type]
                "uni-x",
                45,
                {"average_tuition_fee_annual_gbp": "sixteen thousand"},
            )
        )


def test_review_only_the_newest_delta_is_reviewable() -> None:
    engine = _ReviewEngine(dict(_NEWEST))  # newest is 45

    with pytest.raises(metadata_delta.DeltaNotReviewableError, match="newest is 45"):
        asyncio.run(metadata_delta.review_delta(engine, "uni-x", 44, {}))  # type: ignore[arg-type]


def test_review_refuses_applied_and_failed_deltas() -> None:
    applied = _ReviewEngine(dict(_NEWEST) | {"applied_at": "2026-07-16"})
    with pytest.raises(metadata_delta.DeltaNotReviewableError, match="already went live"):
        asyncio.run(metadata_delta.review_delta(applied, "uni-x", 45, {}))  # type: ignore[arg-type]

    failed = _ReviewEngine(dict(_NEWEST) | {"error": "rate limited"})
    with pytest.raises(metadata_delta.DeltaNotReviewableError, match="re-scrape"):
        asyncio.run(metadata_delta.review_delta(failed, "uni-x", 45, {}))  # type: ignore[arg-type]


def test_review_missing_delta_raises_not_found() -> None:
    engine = _ReviewEngine(None)

    with pytest.raises(metadata_delta.DeltaNotFoundError):
        asyncio.run(metadata_delta.review_delta(engine, "uni-x", 45, {}))  # type: ignore[arg-type]
