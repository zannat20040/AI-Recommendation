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


def test_extract_metadata_prompt_excludes_country_percentage_tables_from_cgpa() -> None:
    """Real bug (2026-10): a course's country-specific admissions table
    (e.g. "Showing requirements for Bangladesh... at 63%-68%... we may
    sometimes accept... at 58%-63%") was getting picked up as
    min_cgpa_required -- a percentage from a different country's grading
    scale, and the lower "sometimes accept" exception figure at that, not
    the university's own standard CGPA requirement. This only guards the
    prompt wording itself (a fake LLM can't prove real Gemini behavior
    changed) -- see this session's live Gemini verification for that."""
    llm = _FakeLLM(ExtractedUniversityMetadata())
    asyncio.run(extract_metadata(llm, CURRENT, "some content"))
    assert "country-specific" in llm.captured["system"]
    assert "min_cgpa_required" in llm.captured["system"]


# ── store_staged_delta: one row per field, superseding prior pending ones ──


class _StoreResult:
    def __init__(self, row_id: int) -> None:
        self._row_id = row_id

    def one(self) -> Any:
        return SimpleNamespace(id=self._row_id)


class _StoreEngine:
    def __init__(self) -> None:
        self.inserted: list[dict[str, Any]] = []
        self.superseded: dict[str, Any] | None = None
        self._next_id = 100

    def begin(self) -> Any:
        engine = self

        class _Ctx:
            async def __aenter__(self) -> Any:
                class _Conn:
                    async def execute(self, stmt: Any, params: dict[str, Any]) -> Any:
                        if stmt is metadata_delta._SUPERSEDE_PENDING_FIELDS:
                            engine.superseded = params
                            return _StoreResult(0)
                        if stmt is metadata_delta._INSERT_STAGED_FIELD:
                            engine.inserted.append(params)
                            row_id = engine._next_id
                            engine._next_id += 1
                            return _StoreResult(row_id)
                        raise AssertionError(f"unexpected statement: {stmt}")

                return _Conn()

            async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                pass

        return _Ctx()


def test_store_staged_delta_inserts_one_row_per_field_after_superseding() -> None:
    engine = _StoreEngine()
    delta = {
        "min_ielts_required": {"current": 6.0, "proposed": 6.5},
        "average_tuition_fee_annual_gbp": {"current": None, "proposed": 15000},
    }

    ids = asyncio.run(
        metadata_delta.store_staged_delta(
            engine, "uni-x", delta, "gemini-3.1-flash-lite"  # type: ignore[arg-type]
        )
    )

    assert ids == [100, 101]
    # superseded BEFORE inserting the new rows, and for every touched field
    assert engine.superseded == {
        "master_university_id": "uni-x",
        "field_names": ["average_tuition_fee_annual_gbp", "min_ielts_required"],
    }
    assert [p["field_name"] for p in engine.inserted] == [
        "average_tuition_fee_annual_gbp",
        "min_ielts_required",
    ]
    assert engine.inserted[0]["error"] is None
    assert json.loads(engine.inserted[0]["proposed_changes"]) == {
        "current": None,
        "proposed": 15000,
    }


def test_store_staged_delta_error_case_stores_one_field_name_null_row() -> None:
    engine = _StoreEngine()

    ids = asyncio.run(
        metadata_delta.store_staged_delta(
            engine, "uni-x", {}, "gemini-3.1-flash-lite", error="rate limited"  # type: ignore[arg-type]
        )
    )

    assert ids == [100]
    assert engine.superseded is None  # nothing to supersede -- no field was proposed
    assert engine.inserted == [
        {
            "master_university_id": "uni-x",
            "field_name": None,
            "proposed_changes": "{}",
            "model_used": "gemini-3.1-flash-lite",
            "error": "rate limited",
        }
    ]


def test_store_staged_delta_empty_delta_is_a_noop() -> None:
    engine = _StoreEngine()

    ids = asyncio.run(
        metadata_delta.store_staged_delta(
            engine, "uni-x", {}, "gemini-3.1-flash-lite"  # type: ignore[arg-type]
        )
    )

    assert ids == []
    assert engine.inserted == []


# ── resolve_pending_field: keep / accept / edit a single field-row, live now ──


class _ResolveResult:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def mappings(self) -> "_ResolveResult":
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def one(self) -> Any:
        return self._rows[0]


class _ResolveEngine:
    """Fake engine for resolve_pending_field: one FOR-UPDATE select, then a
    branch-specific set of writes depending on the action."""

    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row
        self.calls: list[tuple[str, Any]] = []
        self.committed: list[bool] = []

    def begin(self) -> Any:
        engine = self

        class _Ctx:
            async def __aenter__(self) -> Any:
                class _Conn:
                    async def execute(self, stmt: Any, params: dict[str, Any]) -> _ResolveResult:
                        if stmt is metadata_delta._SELECT_FIELD_ROW_FOR_RESOLUTION:
                            rows = [engine.row] if engine.row else []
                            return _ResolveResult(rows)
                        if stmt is metadata_delta._SUPERSEDE_FIELD_ROW:
                            engine.calls.append(("supersede", params["id"]))
                            return _ResolveResult()
                        if stmt is metadata_delta._STAMP_FIELD_ROW_APPLIED:
                            engine.calls.append(("stamp_applied", params["id"]))
                            return _ResolveResult()
                        if stmt is metadata_delta._INSERT_HUMAN_OVERRIDE:
                            engine.calls.append(("insert_override", params))
                            return _ResolveResult([SimpleNamespace(id=99)])
                        if "UPDATE university_metadata SET" in str(stmt):
                            engine.calls.append(("update_live", params))
                            return _ResolveResult()
                        raise AssertionError(f"unexpected statement: {stmt}")

                return _Conn()

            async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                engine.committed.append(exc_type is None)

        return _Ctx()


_PENDING_ROW = {
    "id": 45,
    "field_name": "average_tuition_fee_annual_gbp",
    "proposed_changes": {"current": None, "proposed": 15250},
    "applied_at": None,
    "superseded_at": None,
}


def test_resolve_keep_supersedes_without_touching_live() -> None:
    engine = _ResolveEngine(dict(_PENDING_ROW))

    resolved = asyncio.run(
        metadata_delta.resolve_pending_field(engine, "uni-x", 45, "keep")  # type: ignore[arg-type]
    )

    assert resolved.field_row_id == 45
    assert resolved.field_name == "average_tuition_fee_annual_gbp"
    assert resolved.action == "keep"
    assert resolved.applied_value is None
    assert engine.calls == [("supersede", 45)]
    assert engine.committed == [True]


def test_resolve_accept_applies_the_proposed_value_to_the_same_row() -> None:
    engine = _ResolveEngine(dict(_PENDING_ROW))

    resolved = asyncio.run(
        metadata_delta.resolve_pending_field(engine, "uni-x", 45, "accept")  # type: ignore[arg-type]
    )

    assert resolved.action == "accept"
    assert resolved.applied_value == 15250
    assert engine.calls == [
        ("update_live", {"value": 15250, "master_university_id": "uni-x"}),
        ("stamp_applied", 45),
    ]


def test_resolve_edit_applies_custom_value_and_records_a_human_override() -> None:
    engine = _ResolveEngine(dict(_PENDING_ROW))

    resolved = asyncio.run(
        metadata_delta.resolve_pending_field(
            engine, "uni-x", 45, "edit", "16000"  # type: ignore[arg-type]
        )
    )

    assert resolved.action == "edit"
    assert resolved.field_row_id == 99  # a NEW row records the human override
    assert resolved.applied_value == 16000  # coerced from the string
    assert engine.calls[0] == ("update_live", {"value": 16000, "master_university_id": "uni-x"})
    assert engine.calls[1] == ("supersede", 45)  # original proposal superseded, never mutated
    override_params = engine.calls[2][1]
    assert override_params["field_name"] == "average_tuition_fee_annual_gbp"
    assert json.loads(override_params["proposed_changes"]) == {"current": None, "proposed": 16000}
    assert "field-row #45" in override_params["model_used"]


def test_resolve_edit_requires_a_value() -> None:
    engine = _ResolveEngine(dict(_PENDING_ROW))

    with pytest.raises(metadata_delta.DeltaReviewValidationError, match="requires a value"):
        asyncio.run(
            metadata_delta.resolve_pending_field(
                engine, "uni-x", 45, "edit"  # type: ignore[arg-type]
            )
        )


def test_resolve_edit_rejects_uncoercible_values() -> None:
    engine = _ResolveEngine(dict(_PENDING_ROW))

    with pytest.raises(
        metadata_delta.DeltaReviewValidationError, match="average_tuition_fee_annual_gbp"
    ):
        asyncio.run(
            metadata_delta.resolve_pending_field(
                engine, "uni-x", 45, "edit", "sixteen thousand"  # type: ignore[arg-type]
            )
        )


def test_resolve_missing_field_row_raises_not_found() -> None:
    engine = _ResolveEngine(None)

    with pytest.raises(metadata_delta.DeltaNotFoundError):
        asyncio.run(
            metadata_delta.resolve_pending_field(engine, "uni-x", 45, "keep")  # type: ignore[arg-type]
        )


def test_resolve_refuses_a_run_level_marker_row() -> None:
    marker = dict(_PENDING_ROW) | {"field_name": None, "proposed_changes": {}}
    engine = _ResolveEngine(marker)

    with pytest.raises(metadata_delta.DeltaNotReviewableError, match="no field_name"):
        asyncio.run(
            metadata_delta.resolve_pending_field(engine, "uni-x", 45, "keep")  # type: ignore[arg-type]
        )


def test_resolve_refuses_an_already_applied_row() -> None:
    engine = _ResolveEngine(dict(_PENDING_ROW) | {"applied_at": "2026-07-16"})

    with pytest.raises(metadata_delta.DeltaNotReviewableError, match="already went live"):
        asyncio.run(
            metadata_delta.resolve_pending_field(engine, "uni-x", 45, "keep")  # type: ignore[arg-type]
        )


def test_resolve_refuses_an_already_superseded_row() -> None:
    engine = _ResolveEngine(dict(_PENDING_ROW) | {"superseded_at": "2026-07-16"})

    with pytest.raises(metadata_delta.DeltaNotReviewableError, match="already superseded"):
        asyncio.run(
            metadata_delta.resolve_pending_field(engine, "uni-x", 45, "keep")  # type: ignore[arg-type]
        )


def test_auto_decision_rules() -> None:
    from app.services.metadata_delta import auto_decision

    assert auto_decision(None, True) == "accept"
    assert auto_decision(True, True) == "accept"
    assert auto_decision(True, False) is None  # a false never decides alone
    assert auto_decision(None, False) is None
    assert auto_decision(None, 6.5) == "accept"  # nothing saved yet
    assert auto_decision(0, 6.5) == "accept"  # 0 counts as empty
    assert auto_decision(7.0, 6.5) == "accept"  # the lower minimum wins
    assert auto_decision(6.0, 6.5) == "keep"
    assert auto_decision(6.0, 0) == "keep"  # a 0 is ignored
