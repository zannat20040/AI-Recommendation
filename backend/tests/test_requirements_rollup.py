"""combine(): the deterministic rule the admin chose -- lowest non-zero number,
True if any intake says True."""

import asyncio
from typing import Any

import pytest

from app.services import metadata_delta
from app.services.requirements_rollup import (
    combine,
    intake_text,
    merge_with_current,
    stage_for_intakes,
)


def test_numbers_take_the_lowest_and_ignore_zero_and_missing() -> None:
    out = combine(
        [
            {"min_ielts_required": 6.5, "average_tuition_fee_annual_gbp": 9900},
            {"min_ielts_required": 6.0, "average_tuition_fee_annual_gbp": 0},
            {"min_pte_required": 0},
            {},
        ]
    )
    assert out == {"min_ielts_required": 6.0, "average_tuition_fee_annual_gbp": 9900}


def test_booleans_are_true_if_any_and_false_is_never_proposed() -> None:
    out = combine([{"moi_allowed": False, "scholarship_available": True}, {"moi_allowed": False}])
    assert out == {"scholarship_available": True}


def test_nothing_stated_proposes_nothing() -> None:
    assert combine([{}, {"min_ielts_required": 0}]) == {}


def test_intake_text_includes_scholarship_state() -> None:
    assert "none available" in intake_text({"no_scholarship": True})
    assert intake_text({}) == ""


def test_merge_only_lowers_numbers_and_only_sets_booleans_to_true() -> None:
    current = {"min_ielts_required": 6.5, "min_pte_required": None, "moi_allowed": False}
    found = {"min_ielts_required": 6.0, "min_pte_required": 55, "moi_allowed": True}
    delta = merge_with_current(current, found)
    assert delta["min_ielts_required"]["proposed"] == 6.0  # lower wins
    assert delta["min_pte_required"]["proposed"] == 55  # empty gets filled
    assert delta["moi_allowed"]["proposed"] is True
    # a higher number or an already-true flag changes nothing
    assert (
        merge_with_current(
            {"min_ielts_required": 6.0, "moi_allowed": True},
            {"min_ielts_required": 6.5, "moi_allowed": True},
        )
        == {}
    )


def test_rollup_only_stages_and_never_writes_live(monkeypatch: pytest.MonkeyPatch) -> None:
    staged: list[dict[str, Any]] = []

    class _Result:
        def __init__(self, value: Any) -> None:
            self.value = value

        def scalar(self) -> Any:
            return self.value

        def all(self) -> Any:
            return self.value

    class _Conn:
        async def execute(self, statement: Any, params: dict[str, Any]) -> _Result:
            if "to_jsonb" in str(statement):
                return _Result({"min_ielts_required": None})
            return _Result([("min_ielts_required", {"current": None, "proposed": 5.5})])

        async def __aenter__(self) -> "_Conn":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    class _Engine:
        def connect(self) -> _Conn:
            return _Conn()

    async def fake_extract(llm: Any, current: Any, body: str) -> Any:
        return metadata_delta.ExtractedUniversityMetadata(
            min_ielts_required=6.0, min_pte_required=59
        )

    async def fake_store(engine: Any, uid: str, delta: dict[str, Any], model: str) -> list[int]:
        staged.append(delta)
        return [1]

    monkeypatch.setattr(metadata_delta, "extract_metadata", fake_extract)
    monkeypatch.setattr(metadata_delta, "store_staged_delta", fake_store)
    resolved: list[list[int]] = []

    async def fake_auto_resolve(engine: Any, uid: str, delta: Any, ids: list[int]) -> list[int]:
        resolved.append(ids)  # the rule itself is tested in test_metadata_delta
        return ids

    monkeypatch.setattr(metadata_delta, "auto_resolve", fake_auto_resolve)

    class _Llm:
        model = "fake"

    report = asyncio.run(
        stage_for_intakes(
            _Engine(), _Llm(), "uni-1", [{"english_requirement": "IELTS 6.0, PTE 59"}]
        )
    )

    # 6.0 is higher than the 5.5 still waiting for review, so only PTE is new
    assert report.fields_staged == ["min_pte_required"]
    assert resolved == [[1]]  # clear cases are decided by auto_resolve, not by this function
    assert staged == [{"min_pte_required": {"current": None, "proposed": 59}}]
