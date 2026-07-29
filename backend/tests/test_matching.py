import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import matching
from app.services.matching import (
    MatchResult,
    _alumni_row_predicates,
    _query_text,
    _university_requirement_predicates,
    search,
)
from app.services.matching_reasoning import CandidateInput, MatchReasoningError, RankedCandidate
from app.services.widget import EnglishTestSchema, StudentProfilePayload

_CORE_FIELDS = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": "+1 234 567 8900",
    "previous_major": "Computer Science",
    "previous_degree_level": "BSc",
    "desired_degree_level": "masters",
}


def _student(**overrides: object) -> StudentProfilePayload:
    return StudentProfilePayload(**(_CORE_FIELDS | overrides))


# ── pure predicate/query-text builders -- no DB needed ──


def test_university_requirement_predicates_empty_for_bare_profile() -> None:
    predicates, params = _university_requirement_predicates(_student(), alias="um")
    assert predicates == []
    assert params == {}


def test_university_requirement_predicates_country() -> None:
    predicates, params = _university_requirement_predicates(
        _student(preferred_countries=["United Kingdom", "Canada"]), alias="um"
    )
    assert any("um.country" in p and "ANY" in p for p in predicates)
    assert params["preferred_countries"] == ["united kingdom", "canada"]


def test_university_requirement_predicates_negative_filter() -> None:
    predicates, params = _university_requirement_predicates(
        _student(visa_rejection_history=["Australia"]), alias="um"
    )
    assert any("!= ALL" in p for p in predicates)
    assert params["rejected_countries"] == ["australia"]


def test_university_requirement_predicates_budget() -> None:
    predicates, params = _university_requirement_predicates(
        _student(budget_annual_gbp=15000), alias="um"
    )
    assert any("average_tuition_fee_annual_gbp" in p for p in predicates)
    assert params["budget"] == 15000


def test_university_requirement_predicates_cgpa_converts_to_percentage() -> None:
    predicates, params = _university_requirement_predicates(
        _student(cgpa=3.6, cgpa_scale=4.0), alias="um"
    )
    assert any("min_cgpa_required" in p for p in predicates)
    assert params["student_cgpa_pct"] == pytest.approx(90.0)


def test_university_requirement_predicates_ielts_only_when_test_type_is_ielts() -> None:
    with_ielts, params = _university_requirement_predicates(
        _student(english_test=EnglishTestSchema(test_type="ielts", score=7.0)), alias="um"
    )
    assert any("min_ielts_required" in p for p in with_ielts)
    assert params["student_ielts_score"] == 7.0

    # PTE/TOEFL: no cross-test conversion exists, so this dimension is
    # skipped entirely rather than comparing against the wrong scale
    with_pte, params_pte = _university_requirement_predicates(
        _student(english_test=EnglishTestSchema(test_type="pte", score=70.0)), alias="um"
    )
    assert not any("min_ielts_required" in p for p in with_pte)
    assert "student_ielts_score" not in params_pte


def test_alumni_row_predicates_always_includes_base_defensive_checks() -> None:
    predicates, params = _alumni_row_predicates(_student())
    joined = " ".join(predicates)
    assert "master_university_id IS NOT NULL" in joined
    assert "alumni_cgpa BETWEEN 0 AND 100" in joined
    assert params == {}


def test_alumni_row_predicates_nationality_and_residence() -> None:
    predicates, params = _alumni_row_predicates(
        _student(nationality="Bangladesh", current_residence_country="United Kingdom")
    )
    joined = " ".join(predicates)
    assert "alumni_nationality" in joined
    assert "alumni_current_residence_country" in joined
    assert params["student_nationality"] == "bangladesh"
    assert params["student_residence"] == "united kingdom"


def test_query_text_includes_core_and_optional_fields() -> None:
    text_ = _query_text(
        _student(
            desired_course="AI",
            preferred_countries=["United Kingdom"],
            english_test=EnglishTestSchema(test_type="ielts", score=7.0),
            nationality="Bangladesh",
        )
    )
    assert "BSc" in text_
    assert "Computer Science" in text_
    assert "masters" in text_
    assert "AI" in text_
    assert "United Kingdom" in text_
    assert "IELTS score of 7.0" in text_
    assert "Bangladesh" in text_


# ── search() orchestration -- boundary functions monkeypatched, no real
# DB/Pinecone needed to test path-selection logic ──


class _FakeMatch:
    def __init__(self, id_: str, score: float, metadata: dict[str, Any] | None = None) -> None:
        self.id = id_
        self.score = score
        self.metadata = metadata or {}


def _patch_common(
    monkeypatch: pytest.MonkeyPatch,
    *,
    alumni_candidates: dict[str, tuple[str, str]] | None = None,
) -> None:
    monkeypatch.setattr(matching, "_embed_query_sync", lambda settings, text_: [0.0])
    monkeypatch.setattr(
        matching,
        "_hard_filter_alumni_candidates",
        lambda engine, student: _async_return(alumni_candidates or {}),
    )


def _async_return(value: Any) -> Any:
    async def _coro(*args: object, **kwargs: object) -> Any:
        return value

    return _coro()


def test_search_returns_no_match_when_nothing_qualifies(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_common(monkeypatch, alumni_candidates={})
    monkeypatch.setattr(
        matching, "_hard_filter_universities", lambda engine, student: _async_return({})
    )

    result = asyncio.run(search(engine=object(), settings=_FakeSettings(), student=_student()))  # type: ignore[arg-type]

    assert result == MatchResult(path="no_match", message=matching.NO_MATCH_MESSAGE)


class _FakeSettings:
    alumni_match_threshold = 0.78
    university_match_threshold = 0.85
    pinecone_api_key = "fake"
    pinecone_alumni_index = "alumni"
    pinecone_university_index = "university"
    pinecone_embed_model = "multilingual-e5-large"


def test_search_takes_alumni_path_when_a_candidate_clears_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_common(
        monkeypatch,
        alumni_candidates={"alm-abc": ("uni-live-greenwich", "University of Greenwich")},
    )
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-abc", 0.90)],
    )
    monkeypatch.setattr(
        matching, "get_alumni_story", lambda engine, alumni_id: _async_return("A great story.")
    )
    monkeypatch.setattr(
        matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return(["chunk text"])
    )
    monkeypatch.setattr(matching, "get_structured_llm", lambda settings: object())
    monkeypatch.setattr(
        matching,
        "rank_candidates",
        lambda llm, student, candidates: _async_return(
            [
                RankedCandidate(
                    alumni_id="alm-abc",
                    master_university_id="uni-live-greenwich",
                    university_name="University of Greenwich",
                    rank=1,
                    justification="Good fit.",
                )
            ]
        ),
    )

    result = asyncio.run(search(engine=object(), settings=_FakeSettings(), student=_student()))  # type: ignore[arg-type]

    assert result.path == "alumni_precedent"
    assert result.ranked_candidates[0].alumni_id == "alm-abc"
    assert result.ranked_candidates[0].university_name == "University of Greenwich"


def test_search_falls_through_to_fallback_when_no_alumni_qualifies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_common(
        monkeypatch,
        alumni_candidates={"alm-abc": ("uni-live-greenwich", "University of Greenwich")},
    )
    # below threshold -- doesn't qualify
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-abc", 0.50)],
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return({"uni-x": "Uni X"}),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [_FakeMatch("101", 0.90, {"master_university_id": "uni-x"})],
    )
    monkeypatch.setattr(
        matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return(["chunk text"])
    )
    monkeypatch.setattr(matching, "get_structured_llm", lambda settings: object())
    monkeypatch.setattr(
        matching,
        "rank_candidates",
        lambda llm, student, candidates: _async_return(
            [
                RankedCandidate(
                    alumni_id=None,
                    master_university_id="uni-x",
                    university_name="Uni X",
                    rank=1,
                    justification="Good fit.",
                )
            ]
        ),
    )

    result = asyncio.run(search(engine=object(), settings=_FakeSettings(), student=_student()))  # type: ignore[arg-type]

    assert result.path == "university_fallback"
    assert result.ranked_candidates[0].master_university_id == "uni-x"
    assert result.ranked_candidates[0].university_name == "Uni X"


def test_search_deduplicates_fallback_matches_by_university_keeping_best_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the university index is chunk-grained -- multiple top matches can
    # belong to the SAME university; only its best-scoring chunk should
    # count toward the top-5-distinct-universities cap
    _patch_common(monkeypatch, alumni_candidates={})
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return({"uni-x": "Uni X", "uni-y": "Uni Y"}),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch("101", 0.87, {"master_university_id": "uni-x"}),
            _FakeMatch("102", 0.95, {"master_university_id": "uni-x"}),  # uni-x's real best
            _FakeMatch("201", 0.90, {"master_university_id": "uni-y"}),
        ],
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))
    monkeypatch.setattr(matching, "get_structured_llm", lambda settings: object())
    captured: dict[str, Any] = {}

    async def _fake_rank(
        llm: object, student: object, candidates: list[CandidateInput]
    ) -> list[RankedCandidate]:
        captured["candidates"] = candidates
        return []

    monkeypatch.setattr(matching, "rank_candidates", _fake_rank)

    asyncio.run(search(engine=object(), settings=_FakeSettings(), student=_student()))  # type: ignore[arg-type]

    university_ids = {c.master_university_id for c in captured["candidates"]}
    assert university_ids == {"uni-x", "uni-y"}  # exactly one candidate per university, not 3


# ── _finalize -- never lose already-fetched candidates over an LLM failure ──


def test_finalize_returns_no_match_for_empty_candidates() -> None:
    result = asyncio.run(matching._finalize(_FakeSettings(), _student(), "alumni_precedent", []))  # type: ignore[arg-type]
    assert result == MatchResult(path="no_match", message=matching.NO_MATCH_MESSAGE)


def test_finalize_returns_unranked_candidates_when_reasoning_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(matching, "get_structured_llm", lambda settings: object())

    async def _fake_rank(
        llm: object, student: object, candidates: list[CandidateInput]
    ) -> list[RankedCandidate]:
        raise MatchReasoningError("rate limited")

    monkeypatch.setattr(matching, "rank_candidates", _fake_rank)
    candidates = [
        CandidateInput(
            index=0,
            alumni_id="alm-x",
            master_university_id="uni-x",
            university_name="Uni X",
            story="s",
            chunks=[],
        )
    ]

    result = asyncio.run(
        matching._finalize(_FakeSettings(), _student(), "alumni_precedent", candidates)  # type: ignore[arg-type]
    )

    assert result.path == "alumni_precedent"
    assert result.reasoning_error == "rate limited"
    assert result.ranked_candidates[0].alumni_id == "alm-x"
    assert result.ranked_candidates[0].university_name == "Uni X"


# ── route ──


def test_search_route_returns_result(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_search(
        engine: object, settings: object, payload: StudentProfilePayload
    ) -> MatchResult:
        return MatchResult(path="no_match", message="none found")

    monkeypatch.setattr("app.api.routes.matching.search", fake_search)

    with TestClient(app) as client:
        response = client.post("/matching/search", json=_CORE_FIELDS)

    assert response.status_code == 200
    assert response.json()["path"] == "no_match"


def test_search_route_rejects_invalid_payload() -> None:
    with TestClient(app) as client:
        response = client.post("/matching/search", json={})
    assert response.status_code == 422
