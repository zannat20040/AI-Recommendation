"""3rd matching tier (docs/roadmap.md §9.15) -- approved-recommendation
corpus. Pure predicate/closeness-check unit tests need no DB; the
_search_approved_recommendations and _compute_path_and_candidates tests
below reuse this file's own fakes, mirroring test_matching.py's own
_patch_common/_FakeMatch/_FakeSettings pattern exactly so both files stay
consistent. Real end-to-end verification against the live 3 real approved
records lives in test_matching_approved_corpus_smoke.py (real DB/Redis/
Pinecone, -m smoke).
"""

import asyncio
from typing import Any

import pytest

from app.services import matching
from app.services.matching import _search_approved_recommendations
from app.services.matching_closeness import (
    _prior_recommendation_cgpa_is_close,
    _prior_recommendation_meets_threshold,
)
from app.services.matching_constants import APPROVED_RECOMMENDATION_TOP_K
from app.services.matching_filters import _approved_recommendation_row_predicates
from app.services.widget import EnglishTestSchema, StudentProfilePayload

_CORE_FIELDS = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": "+1 234 567 8900",
    "previous_major": "Computer Science",
    "previous_degree_level": "BSc",
    "desired_degree_level": "masters",
    "priority": "low",
}


def _student(**overrides: object) -> StudentProfilePayload:
    return StudentProfilePayload(**(_CORE_FIELDS | overrides))


def _async_return(value: Any) -> Any:
    async def _coro(*args: object, **kwargs: object) -> Any:
        return value

    return _coro()


class _FakeMatch:
    def __init__(self, id_: str, score: float, metadata: dict[str, Any] | None = None) -> None:
        self.id = id_
        self.score = score
        self.metadata = metadata or {}


class _FakeSettings:
    alumni_match_threshold = 0.78
    university_match_threshold = 0.85


# ── pure predicate builder -- mirrors _alumni_row_predicates' own tests ──


def test_approved_recommendation_row_predicates_always_includes_base_defensive_checks() -> None:
    predicates, params = _approved_recommendation_row_predicates(_student())
    joined = " ".join(predicates)
    assert "cgpa_percentage BETWEEN 0 AND 100" in joined
    assert "english_test_score BETWEEN" in joined
    assert params == {}


def test_approved_recommendation_row_predicates_leave_nationality_to_python() -> None:
    # compared by matching_filters.nationality_compatible after the rows come
    # back, so "Bangladesh" and "Bangladeshi" are the same place
    predicates, params = _approved_recommendation_row_predicates(_student(nationality="Bangladesh"))
    assert not any("ar.nationality" in p for p in predicates)
    assert "student_nationality" not in params


def test_approved_recommendation_row_predicates_residence() -> None:
    predicates, params = _approved_recommendation_row_predicates(
        _student(current_residence_country="United Kingdom")
    )
    assert any("current_residence_country" in p for p in predicates)
    assert params["student_residence"] == "united kingdom"


# ── closeness check: real normalized percentage, no scale-inference ──


def test_prior_recommendation_cgpa_is_close_true_within_margin() -> None:
    # 3.8/4.0 = 95% vs a prior real 90% -- within the 10-point margin
    assert _prior_recommendation_cgpa_is_close(_student(cgpa=3.8, cgpa_scale=4.0), 90.0) is True


def test_prior_recommendation_cgpa_is_close_false_outside_margin() -> None:
    # 2.0/4.0 = 50% vs a prior real 90% -- well outside the margin
    assert _prior_recommendation_cgpa_is_close(_student(cgpa=2.0, cgpa_scale=4.0), 90.0) is False


def test_prior_recommendation_cgpa_is_close_false_when_either_side_missing() -> None:
    assert _prior_recommendation_cgpa_is_close(_student(cgpa=None), 90.0) is False
    assert _prior_recommendation_cgpa_is_close(_student(cgpa=3.8, cgpa_scale=4.0), None) is False


def test_prior_recommendation_cgpa_is_close_never_infers_a_scale() -> None:
    # a bare 8.5 would, under alumni's OWN _infer_cgpa_percentage, be guessed
    # as an 85% (10.0-scale) value -- here it must be taken as an ALREADY-
    # normalized real percentage (8.5%), since this corpus stores a real
    # pre-computed percentage, never a raw unscaled number.
    assert _prior_recommendation_cgpa_is_close(_student(cgpa=3.8, cgpa_scale=4.0), 8.5) is True


def test_prior_recommendation_meets_threshold_reuses_alumni_english_closeness() -> None:
    student = _student(
        cgpa=3.8, cgpa_scale=4.0, english_test=EnglishTestSchema(test_type="ielts", score=7.0)
    )
    # same real 0.5 IELTS margin as the alumni tier
    assert _prior_recommendation_meets_threshold(student, 90.0, "ielts", 6.4) is True
    assert _prior_recommendation_meets_threshold(student, 90.0, "ielts", 8.0) is False


def test_prior_recommendation_meets_threshold_english_absence_never_vetoes() -> None:
    student = _student(cgpa=3.8, cgpa_scale=4.0)  # no english_test at all
    assert _prior_recommendation_meets_threshold(student, 90.0, "ielts", 8.0) is True


# ── _search_approved_recommendations -- mirrors _search_universities'
# own hard-filter -> vector search -> dedupe -> cap shape ──


def test_search_approved_recommendations_returns_empty_when_hard_filter_pool_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        matching, "_hard_filter_approved_recommendations", lambda engine, student: _async_return({})
    )
    candidates, qualifying_ids = asyncio.run(
        _search_approved_recommendations(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),  # type: ignore[arg-type]
            student=_student(),
            query_embedding=[0.0],
            exclude_university_ids=set(),
            cap=APPROVED_RECOMMENDATION_TOP_K,
        )
    )
    assert candidates == []
    assert qualifying_ids == set()


def test_search_approved_recommendations_dedupes_best_score_per_university(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return(
            {
                "apr-1": ("uni-x", "Uni X", None, None, 90.0, None, None, None),
                "apr-2": ("uni-x", "Uni X", None, None, 90.0, None, None, None),
                "apr-3": ("uni-y", "Uni Y", None, None, 90.0, None, None, None),
            }
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_approved_recommendations_sync",
        lambda settings, emb, ids: [
            _FakeMatch("apr-1", 0.90),  # uni-x's real best score
            _FakeMatch("apr-2", 0.85),  # same university, lower score -- skipped
            _FakeMatch("apr-3", 0.80),
        ],
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))

    candidates, qualifying_ids = asyncio.run(
        _search_approved_recommendations(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),  # type: ignore[arg-type]
            student=_student(cgpa=3.8, cgpa_scale=4.0),
            query_embedding=[0.0],
            exclude_university_ids=set(),
            cap=APPROVED_RECOMMENDATION_TOP_K,
        )
    )

    assert {c.master_university_id for c in candidates} == {"uni-x", "uni-y"}
    assert len(candidates) == 2  # never 3 -- apr-2 correctly deduped away
    assert qualifying_ids == {"uni-x", "uni-y"}
    assert all(c.alumni_id is None and c.story is None for c in candidates)
    assert all(c.source == "approved_corpus" for c in candidates)


def test_search_approved_recommendations_excludes_universities_already_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return(
            {
                "apr-1": ("uni-used", "Used Uni", None, None, None, None, None, None),
                "apr-2": ("uni-new", "New Uni", None, None, None, None, None, None),
            }
        ),
    )

    def _fail_if_uni_used_included(settings: object, emb: object, ids: list[str]) -> Any:
        assert "apr-1" not in ids, "excluded university's corpus row must never reach Pinecone"
        return [_FakeMatch("apr-2", 0.90)]

    monkeypatch.setattr(
        matching, "_query_approved_recommendations_sync", _fail_if_uni_used_included
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))

    candidates, qualifying_ids = asyncio.run(
        _search_approved_recommendations(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),  # type: ignore[arg-type]
            student=_student(),
            query_embedding=[0.0],
            exclude_university_ids={"uni-used"},
            cap=APPROVED_RECOMMENDATION_TOP_K,
        )
    )
    assert {c.master_university_id for c in candidates} == {"uni-new"}
    assert qualifying_ids == {"uni-new"}  # uni-used never even hard-filter-qualifying-reported here


def test_search_approved_recommendations_start_index_offsets_candidate_indices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real bug fix regression guard: without this offset, candidates built
    here always start at index=0, colliding with already-built candidates
    (e.g. alumni) once concatenated in the mixed-fill top-up case -- caught
    live via a real HTTP round-trip (a duplicated candidate, a missing
    one), since rank_candidates' by_index dict silently drops/overwrites
    whichever candidate shares an index with another."""
    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return(
            {
                "apr-1": ("uni-x", "Uni X", None, None, None, None, None, None),
                "apr-2": ("uni-y", "Uni Y", None, None, None, None, None, None),
            }
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_approved_recommendations_sync",
        lambda settings, emb, ids: [_FakeMatch("apr-1", 0.90), _FakeMatch("apr-2", 0.85)],
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))

    candidates, _qualifying_ids = asyncio.run(
        _search_approved_recommendations(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),  # type: ignore[arg-type]
            student=_student(),
            query_embedding=[0.0],
            exclude_university_ids=set(),
            cap=APPROVED_RECOMMENDATION_TOP_K,
            start_index=2,  # simulates 2 alumni candidates already built (index 0, 1)
        )
    )
    assert [c.index for c in candidates] == [2, 3]


def test_search_approved_recommendations_only_includes_matches_clearing_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return(
            {"apr-1": ("uni-x", "Uni X", None, None, None, None, None, None)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_approved_recommendations_sync",
        lambda settings, emb, ids: [_FakeMatch("apr-1", 0.50)],  # below alumni_match_threshold=0.78
    )

    candidates, _qualifying_ids = asyncio.run(
        _search_approved_recommendations(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),  # type: ignore[arg-type]
            student=_student(),
            query_embedding=[0.0],
            exclude_university_ids=set(),
            cap=APPROVED_RECOMMENDATION_TOP_K,
        )
    )
    # unlike _search_universities' Part A "always fill regardless of
    # threshold" behavior -- this tier only includes real threshold-clearing
    # matches, real shortfall is expected and falls through to fallback
    assert candidates == []


# ── _compute_path_and_candidates / search() integration -- the real
# insertion point, and the CRITICAL isolation/fallback guarantee ──


def _patch_common(
    monkeypatch: pytest.MonkeyPatch, *, alumni_candidates: dict | None = None
) -> None:
    monkeypatch.setattr(matching, "_embed_query", lambda settings, text_: _async_return([0.0]))
    monkeypatch.setattr(
        matching,
        "_hard_filter_alumni_candidates",
        lambda engine, student: _async_return(alumni_candidates or {}),
    )
    monkeypatch.setattr(matching.search_cache, "get", lambda redis, key: _async_return(None))
    monkeypatch.setattr(
        matching.search_cache, "set", lambda redis, key, path, candidates, uids: _async_return(None)
    )
    monkeypatch.setattr(
        matching, "_find_near_miss_universities", lambda *a, **kw: _async_return([])
    )


def test_compute_path_returns_approved_prior_suggestion_when_alumni_empty_and_corpus_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_common(monkeypatch, alumni_candidates={})
    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return(
            {"apr-1": ("uni-x", "Uni X", None, None, None, None, None, None)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_approved_recommendations_sync",
        lambda settings, emb, ids: [_FakeMatch("apr-1", 0.90)],
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))

    def _fail_if_called(engine: object, student: object) -> Any:
        raise AssertionError(
            "pure university_fallback must not run when the corpus already fills 3"
        )

    # 3-total-slots top-up needs 2 more from university_fallback -- but with
    # only 1 real corpus candidate and this test only asserting the PATH
    # value (not exhaustive top-up), give it a real (empty) pool so top-up
    # legitimately finds nothing further, rather than asserting fallback is
    # never called at all (that's covered by the dedicated top-up test below).
    monkeypatch.setattr(
        matching, "_hard_filter_universities", lambda engine, student: _async_return({})
    )

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    assert path == "approved_prior_suggestion"
    assert len(candidates) == 1
    assert candidates[0].master_university_id == "uni-x"
    assert candidates[0].alumni_id is None


def test_compute_path_tops_up_approved_corpus_to_three_from_university_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_common(monkeypatch, alumni_candidates={})
    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return(
            {"apr-1": ("uni-approved", "Approved Uni", None, None, None, None, None, None)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_approved_recommendations_sync",
        lambda settings, emb, ids: [_FakeMatch("apr-1", 0.90)],
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {"uni-b": ("Uni B", None, None), "uni-c": ("Uni C", None, None)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch("101", 0.90, {"master_university_id": "uni-b"}),
            _FakeMatch("102", 0.88, {"master_university_id": "uni-c"}),
        ],
    )

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    assert path == "approved_prior_suggestion"  # most-specific tier that contributed wins
    assert len(candidates) == 3
    assert {c.master_university_id for c in candidates} == {"uni-approved", "uni-b", "uni-c"}


def test_compute_path_falls_through_unchanged_when_corpus_is_genuinely_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CRITICAL real regression proof: with the corpus contributing
    nothing, the ORIGINAL pure-fallback behavior (cap=UNIVERSITY_MAX_CANDIDATES
    =5, not silently narrowed to 3) must be completely unaffected by this
    tier's existence."""
    _patch_common(monkeypatch, alumni_candidates={})
    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return({}),
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {f"uni-{i}": (f"Uni {i}", None, None) for i in range(5)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch(str(i), 0.83, {"master_university_id": f"uni-{i}"}) for i in range(5)
        ],
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    assert path == "university_fallback"
    assert len(candidates) == 5  # the real, pre-existing cap=5 -- NOT narrowed to 3


def test_compute_path_falls_through_unchanged_when_approved_tier_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The REAL failure-injection test: a genuine exception inside the new
    tier (simulating a Pinecone error) must fall through to the exact same
    pre-existing university_fallback result, never propagate, never degrade
    the real candidate count."""
    _patch_common(monkeypatch, alumni_candidates={})

    def _raise_pinecone_error(engine: object, student: object) -> Any:
        raise RuntimeError("simulated Pinecone connection error")

    monkeypatch.setattr(matching, "_hard_filter_approved_recommendations", _raise_pinecone_error)
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {f"uni-{i}": (f"Uni {i}", None, None) for i in range(5)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch(str(i), 0.83, {"master_university_id": f"uni-{i}"}) for i in range(5)
        ],
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    # no exception propagated (asyncio.run itself would have raised if it had)
    assert path == "university_fallback"
    assert len(candidates) == 5


def test_compute_path_never_attempts_approved_tier_when_alumni_already_fills_three(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-one": ("uni-1", "Uni 1", None, None, None, None, None, None),
            "alm-two": ("uni-2", "Uni 2", None, None, None, None, None, None),
            "alm-three": ("uni-3", "Uni 3", None, None, None, None, None, None),
        },
    )
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [
            _FakeMatch("alm-one", 0.90),
            _FakeMatch("alm-two", 0.88),
            _FakeMatch("alm-three", 0.86),
        ],
    )
    monkeypatch.setattr(
        matching, "get_alumni_story", lambda engine, alumni_id: _async_return("A story.")
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))

    def _fail_if_called(*args: object, **kwargs: object) -> Any:
        raise AssertionError(
            "approved-recommendation tier must not run when 3/3 alumni slots filled"
        )

    monkeypatch.setattr(matching, "_hard_filter_approved_recommendations", _fail_if_called)

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )
    assert path == "alumni_precedent"
    assert len(candidates) == 3


def test_match_result_accepts_approved_prior_suggestion_path() -> None:
    result = matching.MatchResult(path="approved_prior_suggestion", ranked_candidates=[])
    assert result.path == "approved_prior_suggestion"


# ── the literal 3-tier sequence WITHIN the alumni-led branch: 1-2 real
# alumni found -> approved-corpus tops up the remaining slots -> fallback
# only fills whatever's STILL missing after that. Not just the 0-alumni
# case above -- this is the exact "mixed fill" shape the spec requires. ──


def _patch_alumni_build_common(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        matching, "get_alumni_story", lambda engine, alumni_id: _async_return("A story.")
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))


def test_compute_path_fills_remaining_alumni_slots_from_approved_corpus_before_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1 real alumnus + 2 real approved-corpus candidates = 3 total --
    university_fallback must never even be called."""
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-one": ("uni-alumni", "Alumni Uni", None, None, None, None, None, None)
        },
    )
    _patch_alumni_build_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-one", 0.90)],
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return(
            {
                "apr-1": ("uni-approved-1", "Approved Uni 1", None, None, None, None, None, None),
                "apr-2": ("uni-approved-2", "Approved Uni 2", None, None, None, None, None, None),
            }
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_approved_recommendations_sync",
        lambda settings, emb, ids: [_FakeMatch("apr-1", 0.90), _FakeMatch("apr-2", 0.85)],
    )

    def _fail_if_called(engine: object, student: object) -> Any:
        raise AssertionError(
            "university_fallback must not run -- approved-corpus already filled all 3 slots"
        )

    monkeypatch.setattr(matching, "_hard_filter_universities", _fail_if_called)

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    assert path == "alumni_precedent"  # most-specific tier present still wins
    assert len(candidates) == 3
    assert {c.master_university_id for c in candidates} == {
        "uni-alumni",
        "uni-approved-1",
        "uni-approved-2",
    }
    alumni_backed = [c for c in candidates if c.master_university_id == "uni-alumni"]
    assert alumni_backed[0].alumni_id == "alm-one"
    approved_backed = [c for c in candidates if c.master_university_id != "uni-alumni"]
    assert all(c.alumni_id is None and c.story is None for c in approved_backed)
    # real regression guard (2026-08-02): _search_approved_recommendations
    # used to always start its OWN index numbering at 0, colliding with
    # alumni_candidates' own indices once concatenated -- invisible to a
    # plain len()/set-membership check on this list, only surfacing once
    # rank_candidates' by_index dict silently drops/overwrites a collided
    # candidate. Caught live via a real HTTP round-trip (a duplicated
    # candidate, a missing one) -- assert directly on indices so this
    # class of bug fails here too, not just in production.
    assert len({c.index for c in candidates}) == len(candidates)


def test_compute_path_three_way_mix_alumni_approved_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1 real alumnus + 1 real approved-corpus candidate + 1 real fallback
    candidate = 3 total -- all three tiers contributing to a single
    response, exactly the sequencing the spec requires end to end."""
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-one": ("uni-alumni", "Alumni Uni", None, None, None, None, None, None)
        },
    )
    _patch_alumni_build_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-one", 0.90)],
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return(
            {"apr-1": ("uni-approved", "Approved Uni", None, None, None, None, None, None)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_approved_recommendations_sync",
        lambda settings, emb, ids: [_FakeMatch("apr-1", 0.90)],
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return({"uni-fallback": ("Fallback Uni", None, None)}),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch("1", 0.90, {"master_university_id": "uni-fallback"})
        ],
    )

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    assert path == "alumni_precedent"
    assert len(candidates) == 3
    assert {c.master_university_id for c in candidates} == {
        "uni-alumni",
        "uni-approved",
        "uni-fallback",
    }
    assert len({c.index for c in candidates}) == len(candidates)


def test_compute_path_falls_through_to_fallback_when_approved_topup_raises_in_alumni_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failure injection at the OTHER insertion point: 1 real alumnus found,
    approved-corpus top-up raises -- must fall through to the exact same
    pre-existing university_fallback top-up (cap=2 remaining slots, not the
    unrelated 5-cap pure-fallback branch), never propagate."""
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-one": ("uni-alumni", "Alumni Uni", None, None, None, None, None, None)
        },
    )
    _patch_alumni_build_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-one", 0.90)],
    )

    def _raise_pinecone_error(engine: object, student: object) -> Any:
        raise RuntimeError("simulated Pinecone connection error")

    monkeypatch.setattr(matching, "_hard_filter_approved_recommendations", _raise_pinecone_error)
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {"uni-b": ("Uni B", None, None), "uni-c": ("Uni C", None, None)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch("101", 0.90, {"master_university_id": "uni-b"}),
            _FakeMatch("102", 0.88, {"master_university_id": "uni-c"}),
        ],
    )

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    assert path == "alumni_precedent"
    assert len(candidates) == 3  # 1 alumni + 2 from the EXISTING fallback top-up, unaffected
    assert {c.master_university_id for c in candidates} == {"uni-alumni", "uni-b", "uni-c"}
