import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app
from app.services import matching, matching_near_miss, matching_retrieval
from app.services.matching import MatchResult, search, select_depth
from app.services.matching_advisor import NearMissGap, NearMissUniversity
from app.services.matching_closeness import (
    _alumni_cgpa_is_close,
    _alumni_english_is_close,
    _alumni_meets_threshold,
    _infer_cgpa_percentage,
)
from app.services.matching_constants import (
    NEAR_MISS_MAX_CANDIDATES,
    PER_CANDIDATE_CHUNK_TOP_K,
    PROGRAM_TAG_MISMATCH_PENALTY,
    PROGRAM_TAG_MISMATCH_THRESHOLD,
)
from app.services.matching_content_fetch import ChunkContent
from app.services.matching_filters import (
    _alumni_row_predicates,
    _fixed_constraint_predicates,
    _university_requirement_predicates,
    nationality_compatible,
)
from app.services.matching_near_miss import (
    _budget_gap,
    _cgpa_gap,
    _find_near_miss_universities,
    _ielts_gap,
    _pte_gap,
)
from app.services.matching_ranking import (
    CandidateInput,
    MatchReasoningError,
    RankedCandidate,
    RankingResult,
)
from app.services.matching_retrieval import (
    _desired_program_text,
    _query_text,
    _rerank_grounding_chunks,
    _topic_grounding_chunks,
)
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


async def _fake_embed_query(settings: object, text_: str) -> list[float]:
    return [0.0]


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


def test_alumni_row_predicates_filter_residence_in_sql_but_nationality_in_python() -> None:
    predicates, params = _alumni_row_predicates(
        _student(nationality="Bangladesh", current_residence_country="United Kingdom")
    )
    joined = " ".join(predicates)
    assert "alumni_current_residence_country" in joined
    assert params["student_residence"] == "united kingdom"
    # an exact SQL equality on nationality dropped "Bangladeshi" for a student
    # who typed "Bangladesh" -- it is compared by nationality_compatible instead
    assert "alumni_nationality" not in joined
    assert "student_nationality" not in params


@pytest.mark.parametrize(
    ("student_value", "alumnus_value"),
    [
        ("Bangladesh", "Bangladeshi"),
        ("bangladeshi", "BANGLADESH"),
        ("India", "Indian"),
        ("Pakistan", "Pakistani"),
        ("Nigeria", "Nigerian"),
        ("Sri Lanka", "Sri Lankan"),
        ("Ghana", "Ghanaian"),
        ("China", "Chinese"),
        ("United Kingdom", "British"),
        ("Bangladesh", None),  # unknown never excludes
        (None, "Indian"),
    ],
)
def test_nationality_compatible_treats_a_country_and_its_demonym_as_the_same(
    student_value: str | None, alumnus_value: str | None
) -> None:
    assert nationality_compatible(student_value, alumnus_value)


@pytest.mark.parametrize(
    ("student_value", "alumnus_value"),
    [
        ("Bangladesh", "Indian"),
        ("Niger", "Nigeria"),  # two different countries, one a prefix of the other
        ("Nigeria", "Niger"),
        ("India", "Indonesian"),
        ("Pakistan", "Bangladeshi"),
    ],
)
def test_nationality_compatible_still_separates_different_countries(
    student_value: str, alumnus_value: str
) -> None:
    assert not nationality_compatible(student_value, alumnus_value)


def test_alumni_match_threshold_default_covers_the_measured_same_person_scores() -> None:
    # re-measured 2026-10-20 with Gemini embeddings: a query built from an
    # alumnus's own fields scored 0.770 to 0.801 against that alumnus's story
    from app.core.config import Settings

    assert Settings().alumni_match_threshold <= 0.77


# ── near-miss gap math -- pure functions, real deterministic computation,
# never inferred by an LLM. Real Step 1 finding (2026-07-31): only 5/242 real
# universities have min_cgpa_required set, 4 of those on the ambiguous <=10
# scale -- these tests cover both the real-gap and the ambiguous-skip cases. ──


def test_cgpa_gap_none_when_scale_ambiguous() -> None:
    # <=10 could be a 4.0/5.0/10.0-point scale -- real data shows most
    # universities' min_cgpa_required sits here (e.g. Greenwich's real 2.8) --
    # guessing the scale risks reporting a fabricated gap, so this must
    # stay None, never a computed value.
    student = _student(cgpa=2.0, cgpa_scale=4.0)  # 50% -- would "fail" a 2.8 IF percentage
    assert _cgpa_gap(student, min_cgpa_required=2.8) is None


def test_cgpa_gap_none_when_student_meets_requirement() -> None:
    student = _student(cgpa=3.8, cgpa_scale=4.0)  # 95%
    assert _cgpa_gap(student, min_cgpa_required=50.0) is None  # real Ulster-shaped value


def test_cgpa_gap_real_value_when_scale_unambiguous_and_falls_short() -> None:
    student = _student(cgpa=1.6, cgpa_scale=4.0)  # 40%
    gap = _cgpa_gap(student, min_cgpa_required=50.0)  # real Ulster-shaped value
    assert gap is not None
    assert gap.field == "cgpa"
    assert gap.required == 50.0
    assert gap.student_has == pytest.approx(40.0)
    assert gap.gap_fraction == pytest.approx((50.0 - 40.0) / 50.0)


def test_cgpa_gap_none_when_no_requirement_or_no_student_cgpa() -> None:
    assert _cgpa_gap(_student(cgpa=2.0, cgpa_scale=4.0), min_cgpa_required=None) is None
    assert _cgpa_gap(_student(cgpa=None), min_cgpa_required=50.0) is None


def test_ielts_gap_only_when_student_test_type_is_ielts() -> None:
    # exact-test-type-only, no cross-test inference (confirmed design choice)
    pte_student = _student(english_test=EnglishTestSchema(test_type="pte", score=50.0))
    assert _ielts_gap(pte_student, min_ielts_required=6.5) is None

    no_test_student = _student()
    assert _ielts_gap(no_test_student, min_ielts_required=6.5) is None


def test_ielts_gap_real_value_when_short() -> None:
    student = _student(english_test=EnglishTestSchema(test_type="ielts", score=5.5))
    gap = _ielts_gap(student, min_ielts_required=6.5)
    assert gap is not None
    assert gap.field == "ielts"
    assert gap.required == 6.5
    assert gap.student_has == 5.5
    assert gap.gap_fraction == pytest.approx((6.5 - 5.5) / 6.5)


def test_ielts_gap_none_when_meets_or_exceeds() -> None:
    student = _student(english_test=EnglishTestSchema(test_type="ielts", score=7.0))
    assert _ielts_gap(student, min_ielts_required=6.5) is None
    exact = _student(english_test=EnglishTestSchema(test_type="ielts", score=6.5))
    assert _ielts_gap(exact, min_ielts_required=6.5) is None  # exact match -- zero gap, not a "gap"


def test_pte_gap_only_when_student_test_type_is_pte() -> None:
    # same exact-test-type-only discipline as ielts -- an IELTS score is
    # never compared against a PTE requirement
    ielts_student = _student(english_test=EnglishTestSchema(test_type="ielts", score=7.0))
    assert _pte_gap(ielts_student, min_pte_required=59.0) is None


def test_pte_gap_real_value_when_short() -> None:
    student = _student(english_test=EnglishTestSchema(test_type="pte", score=50.0))
    gap = _pte_gap(student, min_pte_required=59.0)
    assert gap is not None
    assert gap.field == "pte"
    assert gap.required == 59.0
    assert gap.student_has == 50.0
    assert gap.gap_fraction == pytest.approx((59.0 - 50.0) / 59.0)


# ── Fix 2 (2026-07-31): real student-vs-alumnus closeness check -- pure
# functions, real deterministic computation, replacing the previous
# unconditional meets_threshold=True for every alumni-backed candidate ──


def test_infer_cgpa_percentage_picks_smallest_fitting_recognized_scale() -> None:
    assert _infer_cgpa_percentage(3.6) == pytest.approx(90.0)  # fits 4.0 scale
    assert _infer_cgpa_percentage(8.5) == pytest.approx(85.0)  # too big for 4.0/5.0, fits 10.0
    assert _infer_cgpa_percentage(72.0) == pytest.approx(72.0)  # only fits 100.0
    assert _infer_cgpa_percentage(4.0) == pytest.approx(100.0)  # exact boundary -- fits 4.0 scale


def test_alumni_cgpa_is_close_true_when_student_matches_or_exceeds() -> None:
    # alumnus at 3.6/4.0 (90%), student at 3.8/4.0 (95%) -- clears with room to spare
    student = _student(cgpa=3.8, cgpa_scale=4.0)
    assert _alumni_cgpa_is_close(student, alumni_cgpa=3.6) is True


def test_alumni_cgpa_is_close_true_within_real_margin() -> None:
    # alumnus at 3.6/4.0 (90%), student at 3.24/4.0 (81%) -- 9 points below,
    # inside the real 10-point closeness margin
    student = _student(cgpa=3.24, cgpa_scale=4.0)
    assert _alumni_cgpa_is_close(student, alumni_cgpa=3.6) is True


def test_alumni_cgpa_is_close_false_when_genuinely_far() -> None:
    # real new case: alumnus at 3.8/4.0 (95%), student at 2.0/4.0 (50%) --
    # 45 points below, nowhere near the real 10-point margin
    student = _student(cgpa=2.0, cgpa_scale=4.0)
    assert _alumni_cgpa_is_close(student, alumni_cgpa=3.8) is False


def test_alumni_cgpa_is_close_false_when_either_side_missing() -> None:
    assert _alumni_cgpa_is_close(_student(cgpa=None), alumni_cgpa=3.6) is False
    assert _alumni_cgpa_is_close(_student(cgpa=3.6, cgpa_scale=4.0), alumni_cgpa=None) is False
    # qualitative-only on both sides -- no numeric crosswalk exists, never
    # silently treated as close
    assert (
        _alumni_cgpa_is_close(_student(grade_descriptor="Third Class"), alumni_cgpa=None) is False
    )


def test_alumni_english_is_close_true_when_no_comparable_data() -> None:
    # alumnus has no test at all -- English never independently vetoes a
    # match it has no real data for
    assert _alumni_english_is_close(_student(), None, None) is True
    # alumnus has ielts, student has none -- not comparable, doesn't veto
    assert _alumni_english_is_close(_student(), "ielts", 7.0) is True
    # different test types -- no cross-test conversion, doesn't veto
    mismatched = _student(english_test=EnglishTestSchema(test_type="pte", score=70.0))
    assert _alumni_english_is_close(mismatched, "ielts", 7.0) is True


def test_alumni_english_is_close_true_within_real_per_test_margin() -> None:
    ielts_close = _student(english_test=EnglishTestSchema(test_type="ielts", score=6.5))
    assert _alumni_english_is_close(ielts_close, "ielts", 7.0) is True  # 0.5 band, within margin
    pte_close = _student(english_test=EnglishTestSchema(test_type="pte", score=60.0))
    assert _alumni_english_is_close(pte_close, "pte", 65.0) is True  # 5 points, within margin


def test_alumni_english_is_close_false_when_genuinely_far() -> None:
    ielts_far = _student(english_test=EnglishTestSchema(test_type="ielts", score=5.5))
    assert _alumni_english_is_close(ielts_far, "ielts", 7.0) is False  # 1.5 bands short


def test_alumni_meets_threshold_true_when_cgpa_close_and_no_english_data() -> None:
    student = _student(cgpa=3.7, cgpa_scale=4.0)
    assert (
        _alumni_meets_threshold(
            student, alumni_cgpa=3.6, alumni_english_test_type=None, alumni_english_test_score=None
        )
        is True
    )


def test_alumni_meets_threshold_true_when_both_cgpa_and_english_close() -> None:
    student = _student(
        cgpa=3.7, cgpa_scale=4.0, english_test=EnglishTestSchema(test_type="ielts", score=6.5)
    )
    assert (
        _alumni_meets_threshold(
            student,
            alumni_cgpa=3.6,
            alumni_english_test_type="ielts",
            alumni_english_test_score=7.0,
        )
        is True
    )


def test_alumni_meets_threshold_false_when_english_far_even_if_cgpa_close() -> None:
    # real, additive veto: CGPA alone being close is no longer sufficient
    # once a real, comparable English score exists and is genuinely far
    student = _student(
        cgpa=3.7, cgpa_scale=4.0, english_test=EnglishTestSchema(test_type="ielts", score=5.0)
    )
    assert (
        _alumni_meets_threshold(
            student,
            alumni_cgpa=3.6,
            alumni_english_test_type="ielts",
            alumni_english_test_score=7.0,
        )
        is False
    )


def test_alumni_meets_threshold_false_when_cgpa_far_regardless_of_english() -> None:
    student = _student(
        cgpa=2.0, cgpa_scale=4.0, english_test=EnglishTestSchema(test_type="ielts", score=7.0)
    )
    assert (
        _alumni_meets_threshold(
            student,
            alumni_cgpa=3.8,
            alumni_english_test_type="ielts",
            alumni_english_test_score=7.0,
        )
        is False
    )


def test_alumni_meets_threshold_false_for_garbage_profile_no_cgpa_no_english() -> None:
    # the real, original bug case: a student with no real academic data at
    # all must never be scored as a confirmed match
    garbage = _student(cgpa=None, english_test=None, grade_descriptor="Third Class")
    assert (
        _alumni_meets_threshold(
            garbage, alumni_cgpa=None, alumni_english_test_type=None, alumni_english_test_score=None
        )
        is False
    )


def test_find_near_miss_universities_ranks_by_smallest_real_gap_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # uni-big-gap: fails CGPA by a lot (large gap_fraction), real score
    # already clears threshold (no content gap) -- should rank LAST.
    # uni-small-gap: fails CGPA by only a little -- should rank FIRST.
    # uni-content-only: passes CGPA entirely, real score just under
    # threshold -- a real content_match_score-only near-miss, middle gap.
    monkeypatch.setattr(
        matching_near_miss,
        "_fetch_near_miss_pool",
        lambda engine, student, exclude_university_ids: _async_return(
            {
                "uni-big-gap": (
                    "Big Gap Uni",
                    None,
                    80.0,
                    None,
                    None,
                    None,
                ),  # student 40% vs req 80%
                "uni-small-gap": (
                    "Small Gap Uni",
                    None,
                    42.0,
                    None,
                    None,
                    None,
                ),  # student 40% vs 42%
                "uni-content-only": ("Content Only Uni", None, None, None, None, None),
            }
        ),
    )

    def _fake_raw_query(settings, query_embedding, university_ids):
        return [
            SimpleNamespace(id="1", score=0.90, metadata={"master_university_id": "uni-big-gap"}),
            SimpleNamespace(id="2", score=0.91, metadata={"master_university_id": "uni-small-gap"}),
            SimpleNamespace(
                id="3", score=0.80, metadata={"master_university_id": "uni-content-only"}
            ),  # 0.85 required -- real, small-ish content gap
        ]

    monkeypatch.setattr(matching_near_miss, "_query_universities_raw_sync", _fake_raw_query)

    student = _student(cgpa=1.6, cgpa_scale=4.0)  # 40%
    result = asyncio.run(
        _find_near_miss_universities(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),
            student=student,
            query_embedding=[0.0],
            exclude_university_ids=set(),
        )
    )

    assert [u.master_university_id for u in result] == [
        "uni-small-gap",
        "uni-content-only",
        "uni-big-gap",
    ]
    assert result[0].gaps[0].field == "cgpa"
    assert result[0].gaps[0].gap_fraction == pytest.approx((42.0 - 40.0) / 42.0)
    assert result[2].gaps[0].gap_fraction == pytest.approx((80.0 - 40.0) / 80.0)


def test_find_near_miss_universities_caps_at_near_miss_max_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = {
        f"uni-{i}": (f"Uni {i}", None, 50.0, None, None, None)
        for i in range(NEAR_MISS_MAX_CANDIDATES + 3)
    }
    monkeypatch.setattr(
        matching_near_miss,
        "_fetch_near_miss_pool",
        lambda engine, student, exclude_university_ids: _async_return(pool),
    )
    monkeypatch.setattr(matching_near_miss, "_query_universities_raw_sync", lambda *a: [])

    student = _student(cgpa=1.6, cgpa_scale=4.0)  # 40% -- fails every university's 50% requirement
    result = asyncio.run(
        _find_near_miss_universities(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),
            student=student,
            query_embedding=[0.0],
            exclude_university_ids=set(),
        )
    )

    assert len(result) == NEAR_MISS_MAX_CANDIDATES  # not arbitrarily fewer


def test_find_near_miss_universities_empty_pool_returns_empty_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        matching_near_miss,
        "_fetch_near_miss_pool",
        lambda engine, student, exclude_university_ids: _async_return({}),
    )
    result = asyncio.run(
        _find_near_miss_universities(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),
            student=_student(),
            query_embedding=[0.0],
            exclude_university_ids=set(),
        )
    )
    assert result == []


# ── near-miss budget gap: an over-budget university is advice, never a match ──


def test_budget_gap_when_tuition_is_above_the_students_budget() -> None:
    gap = _budget_gap(_student(budget_annual_gbp=12000), 18000)
    assert gap is not None
    assert gap.field == "budget"
    assert gap.required == 18000
    assert gap.student_has == 12000
    assert gap.gap_fraction == pytest.approx((18000 - 12000) / 18000)


def test_budget_gap_is_none_when_it_fits_or_nothing_is_known() -> None:
    assert _budget_gap(_student(budget_annual_gbp=12000), 12000) is None  # exactly at budget
    assert _budget_gap(_student(budget_annual_gbp=12000), 9000) is None
    assert _budget_gap(_student(budget_annual_gbp=12000), None) is None  # tuition unknown
    assert _budget_gap(_student(), 18000) is None  # student gave no budget


def test_fixed_constraint_predicates_can_leave_budget_out_for_near_miss() -> None:
    student = _student(budget_annual_gbp=12000, preferred_countries=["United Kingdom"])
    with_budget, params = _fixed_constraint_predicates(student, "um")
    assert any("average_tuition_fee_annual_gbp" in p for p in with_budget)
    assert params["budget"] == 12000

    no_budget, params = _fixed_constraint_predicates(student, "um", include_budget=False)
    assert not any("average_tuition_fee_annual_gbp" in p for p in no_budget)
    assert "budget" not in params
    assert any("country" in p for p in no_budget)  # country is still a hard constraint


_MOI_PREDICATE = "moi_allowed IS NULL OR um.moi_allowed = TRUE"


def _has_moi_predicate(student: StudentProfilePayload) -> bool:
    predicates, _params = _fixed_constraint_predicates(student, "um")
    return any(_MOI_PREDICATE in p for p in predicates)


def test_moi_predicate_applies_with_no_english_test_and_an_moi_letter() -> None:
    assert _has_moi_predicate(_student(english_test=None, moi_accepted=True))


def test_moi_predicate_applies_with_no_english_test_and_fully_english_education() -> None:
    assert _has_moi_predicate(_student(english_test=None, previous_education_fully_english=True))


def test_moi_predicate_absent_when_the_student_has_an_english_test() -> None:
    # a real score always wins; a stale moi_accepted flag must not filter
    student = _student(
        english_test=EnglishTestSchema(test_type="ielts", score=6.5), moi_accepted=True
    )
    assert not _has_moi_predicate(student)


def test_moi_predicate_absent_for_the_conditional_admission_pathway() -> None:
    # neither waived nor an MOI letter: nothing on the university side
    # records who runs such a pathway, so there is nothing to filter on
    assert not _has_moi_predicate(_student(english_test=None))


def test_moi_predicate_stays_in_near_miss_pool_filter() -> None:
    student = _student(english_test=None, moi_accepted=True, budget_annual_gbp=12000)
    predicates, _params = _fixed_constraint_predicates(student, "um", include_budget=False)
    assert any(_MOI_PREDICATE in p for p in predicates)


def test_moi_predicate_reaches_every_tier_through_the_shared_university_predicates() -> None:
    predicates, _params = _university_requirement_predicates(
        _student(english_test=None, moi_accepted=True), "um"
    )
    assert any(_MOI_PREDICATE in p for p in predicates)


def test_find_near_miss_universities_surfaces_over_budget_university_with_budget_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The student clears every academic bar; only the tuition is above budget.
    # (name, apply_url, min_cgpa, min_ielts, min_pte, tuition)
    monkeypatch.setattr(
        matching_near_miss,
        "_fetch_near_miss_pool",
        lambda engine, student, exclude_university_ids: _async_return(
            {
                "uni-slightly-over": ("Slightly Over Uni", None, None, None, None, 13000),
                "uni-way-over": ("Way Over Uni", None, None, None, None, 30000),
                "uni-in-budget": ("In Budget Uni", None, None, None, None, 9000),
            }
        ),
    )
    # every university's real score clears the threshold, so "in budget"
    # has no gap at all and must not appear
    monkeypatch.setattr(
        matching_near_miss,
        "_query_universities_raw_sync",
        lambda *a: [
            SimpleNamespace(id=str(i), score=0.9, metadata={"master_university_id": uid})
            for i, uid in enumerate(["uni-slightly-over", "uni-way-over", "uni-in-budget"])
        ],
    )

    result = asyncio.run(
        _find_near_miss_universities(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),
            student=_student(budget_annual_gbp=12000),
            query_embedding=[0.0],
            exclude_university_ids=set(),
        )
    )

    assert [u.master_university_id for u in result] == ["uni-slightly-over", "uni-way-over"]
    assert result[0].gaps[0].field == "budget"
    assert result[0].gaps[0].gap_fraction == pytest.approx((13000 - 12000) / 13000)


# ── topic-targeted grounding: intake / career chunks reach the reasoning call ──


def _topic_match(chunk_id: int, score: float = 0.8) -> SimpleNamespace:
    return SimpleNamespace(id=str(chunk_id), score=score, metadata={})


def test_topic_chunks_are_appended_after_the_main_ones_without_duplicates() -> None:
    chunks_by_id = {
        1: _chunk(1),
        2: _chunk(2),
        3: _chunk(3),
        4: _chunk(4),
    }
    extra = _topic_grounding_chunks(
        topic_matches=[
            [_topic_match(3), _topic_match(2)],
            [_topic_match(4), _topic_match(3)],
        ],  # intake, career
        chunks_by_id=chunks_by_id,
        already_used={1, 2},  # already in the main grounding set
        desired_program_text="MSc International Business",
    )
    # 2 was already used; 3 appears under both topics but only once
    assert [c.chunk_id for c in extra] == [3, 4]


def test_topic_chunks_skip_a_chunk_about_a_different_program_but_keep_untagged_ones() -> None:
    chunks_by_id = {
        1: _chunk(1, tags=["MSc Nursing"]),  # clearly another program
        2: _chunk(2, tags=["MSc International Business"]),
        3: _chunk(3),  # general, untagged
    }
    extra = _topic_grounding_chunks(
        topic_matches=[[_topic_match(1), _topic_match(2), _topic_match(3)]],
        chunks_by_id=chunks_by_id,
        already_used=set(),
        desired_program_text="MSc International Business",
    )
    assert [c.chunk_id for c in extra] == [2, 3]


def test_topic_chunks_ignore_a_chunk_that_no_longer_exists() -> None:
    extra = _topic_grounding_chunks(
        topic_matches=[[_topic_match(99)]],  # deleted between the query and the lookup
        chunks_by_id={},
        already_used=set(),
        desired_program_text="",
    )
    assert extra == []


def test_fetch_grounding_chunks_adds_intake_and_career_chunks_to_the_main_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, int] = {"topic_queries": 0}
    pool = {i: _chunk(i) for i in range(1, 8)}  # 1-5 main, 6 intake, 7 career

    def fake_main(settings, embedding, university_id):
        return [_topic_match(i) for i in range(1, 6)]

    def fake_topic_query(settings, embedding, university_id):
        calls["topic_queries"] += 1
        return [_topic_match(6)] if embedding == [1.0] else [_topic_match(7)]

    async def fake_topic_embedding(settings, topic):
        return [1.0] if topic == "intake" else [2.0]

    async def fake_get_chunks(engine, ids):
        return [pool[i] for i in ids if i in pool]

    monkeypatch.setattr(matching_retrieval, "_query_one_universitys_chunks_sync", fake_main)
    monkeypatch.setattr(matching_retrieval, "_query_topic_chunks_sync", fake_topic_query)
    monkeypatch.setattr(matching_retrieval, "_topic_embedding", fake_topic_embedding)
    monkeypatch.setattr(matching_retrieval, "get_chunks_by_ids", fake_get_chunks)

    texts = asyncio.run(
        matching_retrieval._fetch_grounding_chunks(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),  # type: ignore[arg-type]
            query_embedding=[0.0],
            master_university_id="uni-x",
            student=_student(),
        )
    )

    assert texts == [pool[i].raw_chunked_data for i in (1, 2, 3, 4, 5, 6, 7)]
    assert calls["topic_queries"] == 2  # one per topic


def test_fetch_grounding_chunks_survives_a_failing_topic_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = {i: _chunk(i) for i in range(1, 4)}

    async def failing_topic_embedding(settings, topic):
        raise RuntimeError("embedding service down")

    async def fake_get_chunks(engine, ids):
        return [pool[i] for i in ids if i in pool]

    monkeypatch.setattr(
        matching_retrieval,
        "_query_one_universitys_chunks_sync",
        lambda settings, embedding, uid: [_topic_match(i) for i in (1, 2, 3)],
    )
    monkeypatch.setattr(matching_retrieval, "_topic_embedding", failing_topic_embedding)
    monkeypatch.setattr(matching_retrieval, "get_chunks_by_ids", fake_get_chunks)

    texts = asyncio.run(
        matching_retrieval._fetch_grounding_chunks(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),  # type: ignore[arg-type]
            query_embedding=[0.0],
            master_university_id="uni-x",
            student=_student(),
        )
    )
    # the main chunks still reach the reasoning call
    assert texts == [pool[i].raw_chunked_data for i in (1, 2, 3)]


def test_reasoning_prompt_asks_for_intake_duration_and_career_outlook() -> None:
    from app.services.matching_ranking import REASONING_SYSTEM_PROMPT

    assert "Intake timing" in REASONING_SYSTEM_PROMPT
    assert "Course length / study mode" in REASONING_SYSTEM_PROMPT
    assert "post-study work" in REASONING_SYSTEM_PROMPT


# ── Sprint 8 Part B: fuzzy program-match re-rank (never a hard Pinecone filter) ──


def test_desired_program_text_combines_degree_level_and_course() -> None:
    student = _student(desired_degree_level="MSc", desired_course="Data Science")
    text = _desired_program_text(student)
    assert text == "MSc Data Science"


def test_desired_program_text_falls_back_to_previous_major_when_course_is_blank() -> None:
    # _CORE_FIELDS' previous_major is "Computer Science" -- no desired_course
    # given, so the subject-matter signal falls back to the student's prior
    # field of study instead of leaving degree_level with no subject at all.
    text = _desired_program_text(_student(desired_degree_level="MSc", desired_course=None))
    assert text == "MSc Computer Science"


def test_desired_program_text_falls_back_to_degree_level_alone_when_both_absent() -> None:
    text = _desired_program_text(
        _student(desired_degree_level="MBA", desired_course=None, previous_major="")
    )
    assert text == "MBA"


def _chunk(chunk_id: int, tags: list[str] | None = None) -> ChunkContent:
    return ChunkContent(
        chunk_id=chunk_id,
        master_university_id="uni-x",
        data_type=None,
        raw_chunked_data=f"content {chunk_id}",
        detected_program_tags=tags or [],
    )


def _match(chunk_id: int, score: float) -> SimpleNamespace:
    return SimpleNamespace(id=str(chunk_id), score=score)


def test_rerank_never_penalizes_untagged_chunks() -> None:
    """General/university-wide content (no tags) is the normal, common
    case -- it must never lose rank just because the student named a
    program the chunk itself never claims to be about."""
    matches = [_match(1, 0.9), _match(2, 0.8)]
    chunks_by_id = {1: _chunk(1, tags=[]), 2: _chunk(2, tags=[])}

    result = _rerank_grounding_chunks(matches, chunks_by_id, "MSc Data Science")

    assert [c.chunk_id for c in result] == [1, 2]  # raw score order, unchanged


def test_rerank_softly_penalizes_mismatched_program_tags() -> None:
    """A higher-raw-score chunk tagged for a different program drops below a
    lower-raw-score chunk that actually matches -- the real Brunel MBA-vs-
    Engineering leakage this fixes."""
    matches = [_match(1, 0.9), _match(2, 0.85)]
    chunks_by_id = {
        1: _chunk(1, tags=["MSc Finance"]),  # higher raw score, wrong program
        2: _chunk(2, tags=["MSc Data Science"]),  # lower raw score, right program
    }

    result = _rerank_grounding_chunks(matches, chunks_by_id, "MSc Data Science")

    assert [c.chunk_id for c in result] == [2, 1]
    # sanity: the penalty is real and soft, not a hard drop -- chunk 1 still appears
    assert 0.9 * PROGRAM_TAG_MISMATCH_PENALTY < 0.85


def test_rerank_does_not_penalize_a_matching_tag() -> None:
    matches = [_match(1, 0.7)]
    chunks_by_id = {1: _chunk(1, tags=["MSc Data Science"])}

    result = _rerank_grounding_chunks(matches, chunks_by_id, "MSc Data Science")

    assert [c.chunk_id for c in result] == [1]


def test_rerank_skips_a_chunk_id_missing_from_postgres() -> None:
    """Deleted between the Pinecone query and this Postgres lookup -- drop
    just this one match, same per-record isolation used elsewhere here."""
    matches = [_match(1, 0.9), _match(2, 0.8)]
    chunks_by_id = {1: _chunk(1)}  # chunk_id=2 no longer exists

    result = _rerank_grounding_chunks(matches, chunks_by_id, "")

    assert [c.chunk_id for c in result] == [1]


def test_rerank_truncates_to_final_grounding_count() -> None:
    """The raw retrieval pool is wider than PER_CANDIDATE_CHUNK_TOP_K, but
    the reasoning call must still only ever receive PER_CANDIDATE_CHUNK_TOP_K
    -- Part B must not silently grow Sprint 7's token-cost budget."""
    pool_size = PER_CANDIDATE_CHUNK_TOP_K + 15
    matches = [_match(i, score=1.0 - i * 0.01) for i in range(pool_size)]
    chunks_by_id = {i: _chunk(i) for i in range(pool_size)}

    result = _rerank_grounding_chunks(matches, chunks_by_id, "")

    assert len(result) == PER_CANDIDATE_CHUNK_TOP_K


def test_program_tag_mismatch_threshold_is_a_real_fuzzy_cutoff() -> None:
    """Documents the actual scale/direction: rapidfuzz's 0-100 ratio, below
    which a chunk's own tags are treated as a different program."""
    assert 0 < PROGRAM_TAG_MISMATCH_THRESHOLD < 100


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
    alumni_candidates: (
        dict[
            str,
            tuple[
                str,
                str,
                str | None,
                bool | None,
                float | None,
                str | None,
                str | None,
                float | None,
            ],
        ]
        | None
    ) = None,
) -> None:
    monkeypatch.setattr(matching, "_embed_query", _fake_embed_query)
    monkeypatch.setattr(
        matching,
        "_hard_filter_alumni_candidates",
        lambda engine, student: _async_return(alumni_candidates or {}),
    )
    # these tests exercise _compute_path_and_candidates, not the Sprint 8
    # cache (search_cache.py has its own dedicated tests) -- always miss,
    # never actually touch Redis
    monkeypatch.setattr(matching.search_cache, "get", lambda redis, key: _async_return(None))
    monkeypatch.setattr(
        matching.search_cache, "set", lambda redis, key, path, candidates, uids: _async_return(None)
    )
    # THIN_RESULT_CANDIDATE_COUNT extension: _finalize now also runs a real
    # near-miss search whenever a real result has 1 candidate -- several
    # tests here deliberately end up with exactly 1 (topup/dedup edge
    # cases), which isn't what they're testing. Default to "found nothing
    # near-miss-worthy" so those tests aren't forced to reason about a real
    # DB/Pinecone call that's incidental to what they actually assert;
    # tests that DO care about this behavior override it below.
    monkeypatch.setattr(
        matching, "_find_near_miss_universities", lambda *a, **kw: _async_return([])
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
    # no_match now also runs a real near-miss search (_finalize_no_match) --
    # nothing genuinely qualifies here either, so it returns no near-misses
    # and improvement_advice stays None.
    monkeypatch.setattr(
        matching, "_find_near_miss_universities", lambda *a, **kw: _async_return([])
    )

    result = asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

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
        alumni_candidates={
            "alm-abc": (
                "uni-live-greenwich",
                "University of Greenwich",
                None,
                None,
                None,
                None,
                None,
                None,
            )
        },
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
    # only 1 of 3 alumni slots filled -- the top-up path now always checks
    # the university pool; {} simulates none qualifying, keeping this test's
    # single-candidate scenario intact
    monkeypatch.setattr(
        matching, "_hard_filter_universities", lambda engine, student: _async_return({})
    )
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    monkeypatch.setattr(
        matching,
        "rank_candidates",
        lambda llm, student, candidates: _async_return(
            RankingResult(
                opening_message="",
                ranked_candidates=[
                    RankedCandidate(
                        alumni_id="alm-abc",
                        source="alumni",
                        master_university_id="uni-live-greenwich",
                        university_name="University of Greenwich",
                        rank=1,
                        justification="Good fit.",
                    )
                ],
                closing_advice="",
            )
        ),
    )

    result = asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    assert result.path == "alumni_precedent"
    assert result.ranked_candidates[0].alumni_id == "alm-abc"
    assert result.ranked_candidates[0].university_name == "University of Greenwich"


def test_search_falls_through_to_fallback_when_no_alumni_qualifies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-abc": (
                "uni-live-greenwich",
                "University of Greenwich",
                None,
                None,
                None,
                None,
                None,
                None,
            )
        },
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
        lambda engine, student: _async_return({"uni-x": ("Uni X", None, None)}),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [_FakeMatch("101", 0.90, {"master_university_id": "uni-x"})],
    )
    monkeypatch.setattr(
        matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return(["chunk text"])
    )
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    monkeypatch.setattr(
        matching,
        "rank_candidates",
        lambda llm, student, candidates: _async_return(
            RankingResult(
                opening_message="",
                ranked_candidates=[
                    RankedCandidate(
                        alumni_id=None,
                        master_university_id="uni-x",
                        university_name="Uni X",
                        rank=1,
                        justification="Good fit.",
                    )
                ],
                closing_advice="",
            )
        ),
    )

    result = asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    assert result.path == "university_fallback"
    assert result.ranked_candidates[0].master_university_id == "uni-x"
    assert result.ranked_candidates[0].university_name == "Uni X"


def test_search_dedupes_alumni_candidates_by_university_keeping_best_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # real bug, confirmed 2026-07-31: 2+ real alumni can share the same real
    # master_university_id (live dev DB: uni-9812a0febccb has exactly 2) --
    # this must never produce two separate ranked_candidates entries for
    # the same real university (real symptom: rendered as "1. test 2" /
    # "2. test 2" in the widget, plus a real React duplicate-key error).
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-best": (
                "uni-dup",
                "Duplicate University",
                None,
                None,
                None,
                None,
                None,
                None,
            ),
            "alm-second": (
                "uni-dup",
                "Duplicate University",
                None,
                None,
                None,
                None,
                None,
                None,
            ),
        },
    )
    _patch_topup_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        # Pinecone returns score-descending -- alm-best is the real best match
        lambda settings, emb, ids: [_FakeMatch("alm-best", 0.95), _FakeMatch("alm-second", 0.90)],
    )
    # no other real university available for top-up -- isolates the dedup
    # behavior from the separately-tested top-up mechanics
    monkeypatch.setattr(
        matching, "_hard_filter_universities", lambda engine, student: _async_return({})
    )
    captured: dict[str, Any] = {}
    _capture_rank_candidates(monkeypatch, captured)

    asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    candidates = captured["candidates"]
    assert len(candidates) == 1  # alm-second never became a second "uni-dup" entry
    assert candidates[0].alumni_id == "alm-best"  # the real higher-scoring one kept
    assert candidates[0].master_university_id == "uni-dup"


def test_search_threads_apply_url_from_hard_filter_into_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """apply_url flows university_metadata -> _hard_filter_* -> CandidateInput
    exactly like university_name -- real threading, not just a schema field
    that happens to exist. Covers both the alumni-led and fallback builders."""
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-abc": (
                "uni-alumni",
                "Alumni University",
                "https://alumni-uni.ac.uk/apply",
                None,
                None,
                None,
                None,
                None,
            )
        },
    )
    _patch_topup_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-abc", 0.90)],
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {"uni-fallback": ("Fallback University", "https://fallback-uni.ac.uk/apply", None)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch("101", 0.90, {"master_university_id": "uni-fallback"})
        ],
    )
    captured: dict[str, Any] = {}
    _capture_rank_candidates(monkeypatch, captured)

    asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    by_uni = {c.master_university_id: c.apply_url for c in captured["candidates"]}
    assert by_uni["uni-alumni"] == "https://alumni-uni.ac.uk/apply"
    assert by_uni["uni-fallback"] == "https://fallback-uni.ac.uk/apply"


def test_search_threads_scholarship_available_from_hard_filter_into_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """scholarship_available flows university_metadata -> _hard_filter_* ->
    CandidateInput exactly like apply_url/university_name -- 2026-07-31,
    first time this column is wired into the matching pipeline at all.
    Covers both the alumni-led and fallback builders, and both real values
    (True/False), not just the None default."""
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-abc": ("uni-alumni", "Alumni University", None, True, None, None, None, None)
        },
    )
    _patch_topup_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-abc", 0.90)],
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {"uni-fallback": ("Fallback University", None, False)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch("101", 0.90, {"master_university_id": "uni-fallback"})
        ],
    )
    captured: dict[str, Any] = {}
    _capture_rank_candidates(monkeypatch, captured)

    asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    by_uni = {c.master_university_id: c.scholarship_available for c in captured["candidates"]}
    assert by_uni["uni-alumni"] is True
    assert by_uni["uni-fallback"] is False


def test_finalize_unranked_fallback_carries_apply_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reasoning-failure unranked path (_finalize) must not drop
    apply_url either -- same real-data-loss risk class as university_name."""
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    monkeypatch.setattr(matching, "_embed_query", _fake_embed_query)
    monkeypatch.setattr(
        matching, "_find_near_miss_universities", lambda *a, **kw: _async_return([])
    )

    async def _fake_rank(
        llm: object, student: object, candidates: list[CandidateInput]
    ) -> list[RankedCandidate]:
        raise MatchReasoningError("rate limited")

    monkeypatch.setattr(matching, "rank_candidates", _fake_rank)
    candidates = [
        CandidateInput(
            index=0,
            alumni_id=None,
            master_university_id="uni-x",
            university_name="Uni X",
            apply_url="https://uni-x.ac.uk/apply",
            story=None,
            chunks=[],
        )
    ]

    result = asyncio.run(
        matching._finalize(object(), _FakeSettings(), _student(), "university_fallback", candidates)  # type: ignore[arg-type]
    )

    assert result.ranked_candidates[0].apply_url == "https://uni-x.ac.uk/apply"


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
        lambda engine, student: _async_return(
            {"uni-x": ("Uni X", None, None), "uni-y": ("Uni Y", None, None)}
        ),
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
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    captured: dict[str, Any] = {}

    async def _fake_rank(
        llm: object, student: object, candidates: list[CandidateInput]
    ) -> RankingResult:
        captured["candidates"] = candidates
        return RankingResult(opening_message="", ranked_candidates=[], closing_advice="")

    monkeypatch.setattr(matching, "rank_candidates", _fake_rank)

    asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    university_ids = {c.master_university_id for c in captured["candidates"]}
    assert university_ids == {"uni-x", "uni-y"}  # exactly one candidate per university, not 3


# ── Part A (2026-07-31): ALWAYS fill to the target count -- real
# investigation confirmed every realistic profile against the live
# 242-university dataset scored ZERO universities at/above
# university_match_threshold=0.85, so this fill behavior is the PRIMARY
# real-world case, not a rare edge case. ──


def test_search_universities_fills_below_threshold_to_reach_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {
                "uni-a": ("Uni A", None, None),
                "uni-b": ("Uni B", None, None),
                "uni-c": ("Uni C", None, None),
                "uni-d": ("Uni D", None, None),
                "uni-e": ("Uni E", None, None),
            }
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch("1", 0.90, {"master_university_id": "uni-a"}),  # clears 0.85
            _FakeMatch("2", 0.86, {"master_university_id": "uni-b"}),  # clears 0.85
            _FakeMatch("3", 0.83, {"master_university_id": "uni-c"}),  # real score, below
            _FakeMatch("4", 0.81, {"master_university_id": "uni-d"}),  # real score, below
            _FakeMatch("5", 0.79, {"master_university_id": "uni-e"}),  # real score, below
        ],
    )

    top_universities, _candidate_pool = asyncio.run(
        matching._search_universities(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),
            student=_student(),
            query_embedding=[0.0],
            exclude_university_ids=set(),
            cap=5,
        )
    )

    assert len(top_universities) == 5  # ALWAYS fills to cap, never stops at the 2 real clears
    by_uid = {uid: meets for uid, _score, meets in top_universities}
    assert by_uid["uni-a"] is True
    assert by_uid["uni-b"] is True
    assert by_uid["uni-c"] is False
    assert by_uid["uni-d"] is False
    assert by_uid["uni-e"] is False
    # cleared candidates still sort ahead of filled ones, both internally
    # sorted by real score descending
    assert [uid for uid, _s, _m in top_universities] == [
        "uni-a",
        "uni-b",
        "uni-c",
        "uni-d",
        "uni-e",
    ]


def test_search_universities_returns_fewer_than_cap_when_pool_itself_is_smaller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # honest limitation, not a bug: only 2 real universities were ever
    # scored at all (e.g. the chunk-grained raw top_k pool didn't surface
    # more distinct universities) -- "always fill to cap" can't invent a
    # 3rd real candidate that was never scored.
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {"uni-a": ("Uni A", None, None), "uni-b": ("Uni B", None, None)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch("1", 0.80, {"master_university_id": "uni-a"}),
            _FakeMatch("2", 0.79, {"master_university_id": "uni-b"}),
        ],
    )

    top_universities, _candidate_pool = asyncio.run(
        matching._search_universities(
            engine=object(),  # type: ignore[arg-type]
            settings=_FakeSettings(),
            student=_student(),
            query_embedding=[0.0],
            exclude_university_ids=set(),
            cap=5,
        )
    )

    assert len(top_universities) == 2  # not padded to 5 -- nothing more was real/available
    assert all(meets is False for _uid, _score, meets in top_universities)


def test_compute_path_and_candidates_still_returns_university_fallback_when_all_below_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the real headline finding this Part A fixes: previously this exact
    # shape (real candidates exist, none clear threshold) produced
    # path="no_match" with 0 candidates -- now it must still return real,
    # honestly-flagged candidates.
    _patch_common(monkeypatch, alumni_candidates={})
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return({"uni-x": ("Uni X", None, None)}),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [_FakeMatch("1", 0.83, {"master_university_id": "uni-x"})],
    )
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    assert path == "university_fallback"  # never no_match -- a real candidate exists
    assert len(candidates) == 1
    assert candidates[0].meets_threshold is False


def test_compute_path_and_candidates_no_match_only_when_pool_is_genuinely_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_common(monkeypatch, alumni_candidates={})
    monkeypatch.setattr(
        matching, "_hard_filter_universities", lambda engine, student: _async_return({})
    )

    path, candidates, _qualifying_ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    assert path == "no_match"
    assert candidates == []


# ── alumni-led path tops up to ALUMNI_TOP_K from the university pool when
# fewer than ALUMNI_TOP_K real alumni candidates are found ──


def _patch_topup_common(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        matching, "get_alumni_story", lambda engine, alumni_id: _async_return("A great story.")
    )
    monkeypatch.setattr(
        matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return(["chunk text"])
    )
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())


def _capture_rank_candidates(monkeypatch: pytest.MonkeyPatch, captured: dict[str, Any]) -> None:
    async def _fake_rank(
        llm: object, student: object, candidates: list[CandidateInput]
    ) -> RankingResult:
        captured["candidates"] = candidates
        return RankingResult(opening_message="", ranked_candidates=[], closing_advice="")

    monkeypatch.setattr(matching, "rank_candidates", _fake_rank)


def test_search_tops_up_one_alumni_match_to_three_from_university_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1 of 3 alumni slots filled -- the other 2 should come from the
    # university-wide pool, not be left empty
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-abc": (
                "uni-alumni",
                "Alumni's University",
                None,
                None,
                None,
                None,
                None,
                None,
            )
        },
    )
    _patch_topup_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-abc", 0.90)],
    )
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
    captured: dict[str, Any] = {}
    _capture_rank_candidates(monkeypatch, captured)

    result = asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    assert result.path == "alumni_precedent"
    candidates = captured["candidates"]
    assert len(candidates) == 3
    assert {c.alumni_id for c in candidates} == {"alm-abc", None}
    assert {c.master_university_id for c in candidates} == {"uni-alumni", "uni-b", "uni-c"}


def test_search_tops_up_two_alumni_matches_to_three_from_university_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2 of 3 alumni slots filled -- exactly 1 more should come from the
    # university-wide pool, capped at 1 (not the pure-fallback cap of 5)
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-one": (
                "uni-alumni-1",
                "Alumni University One",
                None,
                None,
                None,
                None,
                None,
                None,
            ),
            "alm-two": (
                "uni-alumni-2",
                "Alumni University Two",
                None,
                None,
                None,
                None,
                None,
                None,
            ),
        },
    )
    _patch_topup_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-one", 0.90), _FakeMatch("alm-two", 0.85)],
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {
                "uni-b": ("Uni B", None, None),
                "uni-c": ("Uni C", None, None),
                "uni-d": ("Uni D", None, None),
            }
        ),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [
            _FakeMatch("101", 0.90, {"master_university_id": "uni-b"}),
            _FakeMatch("102", 0.88, {"master_university_id": "uni-c"}),
            _FakeMatch("103", 0.86, {"master_university_id": "uni-d"}),
        ],
    )
    captured: dict[str, Any] = {}
    _capture_rank_candidates(monkeypatch, captured)

    asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    candidates = captured["candidates"]
    assert len(candidates) == 3  # 2 alumni + exactly 1 top-up, not all 3 qualifying universities
    topup = [c for c in candidates if c.alumni_id is None]
    assert len(topup) == 1
    assert topup[0].master_university_id == "uni-b"  # the best-scoring qualifying university


def test_search_topup_excludes_a_university_already_used_by_an_alumni_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the critical dedup case: a university already represented by an
    # alumni match must be excluded BEFORE the Pinecone query (never part
    # of the $in filter), not filtered out of the results afterward --
    # otherwise it could waste a top_k slot and silently return fewer real
    # candidates than actually available
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-abc": ("uni-shared", "Shared University", None, None, None, None, None, None)
        },
    )
    _patch_topup_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-abc", 0.90)],
    )
    # the hard filter legitimately returns uni-shared too (it's a real
    # qualifying university on its own merits) -- the topup logic must
    # still exclude it
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {"uni-shared": ("Shared University", None, None), "uni-b": ("Uni B", None, None)}
        ),
    )
    queried_ids: dict[str, Any] = {}

    def _fake_query(settings: object, emb: object, ids: list[str]) -> list[Any]:
        queried_ids["ids"] = ids
        return [_FakeMatch("101", 0.99, {"master_university_id": "uni-b"})]

    monkeypatch.setattr(matching, "_query_universities_raw_sync", _fake_query)
    captured: dict[str, Any] = {}
    _capture_rank_candidates(monkeypatch, captured)

    asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    # excluded BEFORE the query -- uni-shared must never appear in the ids
    # passed to Pinecone, not just be absent from the final results
    assert "uni-shared" not in queried_ids["ids"]
    university_ids = [c.master_university_id for c in captured["candidates"]]
    assert university_ids.count("uni-shared") == 1  # only via the alumni candidate, never twice


def test_search_assigns_unique_sequential_indices_across_alumni_and_topup_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # _build_alumni_candidates and _build_fallback_candidates each
    # independently index from their own local list -- without an offset,
    # concatenating them would produce colliding index=0 entries, and
    # rank_candidates' by_index lookup depends on indices being unique
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-abc": ("uni-alumni", "Alumni University", None, None, None, None, None, None)
        },
    )
    _patch_topup_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-abc", 0.90)],
    )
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
    captured: dict[str, Any] = {}
    _capture_rank_candidates(monkeypatch, captured)

    asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    indices = sorted(c.index for c in captured["candidates"])
    assert indices == [0, 1, 2]  # unique and contiguous, not colliding at 0


def test_search_skips_topup_entirely_when_all_three_alumni_slots_are_filled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-one": ("uni-1", "Uni One", None, None, None, None, None, None),
            "alm-two": ("uni-2", "Uni Two", None, None, None, None, None, None),
            "alm-three": ("uni-3", "Uni Three", None, None, None, None, None, None),
        },
    )
    _patch_topup_common(monkeypatch)
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [
            _FakeMatch("alm-one", 0.90),
            _FakeMatch("alm-two", 0.88),
            _FakeMatch("alm-three", 0.86),
        ],
    )

    def _fail_if_called(engine: object, student: object) -> Any:
        raise AssertionError("_hard_filter_universities must not be called when 3/3 slots filled")

    monkeypatch.setattr(matching, "_hard_filter_universities", _fail_if_called)
    captured: dict[str, Any] = {}
    _capture_rank_candidates(monkeypatch, captured)

    asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    assert len(captured["candidates"]) == 3


def test_search_falls_through_to_university_fallback_when_every_alumni_story_fetch_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # today: if every qualifying alumnus's story fetch fails (e.g. deleted
    # between the Pinecone search and this fetch), _build_alumni_candidates
    # returns [] -- this must fall through to the pure university pool
    # rather than giving up with no_match over an unrelated alumni-side gap
    _patch_common(
        monkeypatch,
        alumni_candidates={
            "alm-abc": ("uni-alumni", "Alumni University", None, None, None, None, None, None)
        },
    )
    monkeypatch.setattr(
        matching,
        "_query_alumni_candidates_sync",
        lambda settings, emb, ids: [_FakeMatch("alm-abc", 0.90)],
    )
    monkeypatch.setattr(matching, "get_alumni_story", lambda engine, alumni_id: _async_return(None))
    monkeypatch.setattr(
        matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return(["chunk text"])
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return({"uni-x": ("Uni X", None, None)}),
    )
    monkeypatch.setattr(
        matching,
        "_query_universities_raw_sync",
        lambda settings, emb, ids: [_FakeMatch("101", 0.90, {"master_university_id": "uni-x"})],
    )
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    captured: dict[str, Any] = {}
    _capture_rank_candidates(monkeypatch, captured)

    result = asyncio.run(  # type: ignore[arg-type]
        search(engine=object(), settings=_FakeSettings(), redis=object(), student=_student())
    )

    assert result.path == "university_fallback"
    assert len(captured["candidates"]) == 1
    assert captured["candidates"][0].master_university_id == "uni-x"


# ── Sprint 8 Part A: search() caches the pre-reasoning result -- real Redis,
# since this is exactly the class of bug a mock would paper over. Does NOT
# use _patch_common (which stubs search_cache.get/set to always-miss for the
# other tests above) -- this test needs the real cache behavior. ──


def test_search_cache_hit_skips_recomputing_hard_filter_and_vector_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from redis.asyncio import Redis

    from app.core.config import Settings as RealSettings

    student = _student()
    call_count = {"n": 0}

    async def fake_compute(
        engine: object, settings: object, student: object
    ) -> tuple[str, list[CandidateInput], set[str]]:
        call_count["n"] += 1
        return (
            "alumni_precedent",
            [
                CandidateInput(
                    index=0,
                    alumni_id="alm-x",
                    source="alumni",
                    master_university_id="uni-x",
                    university_name="Uni X",
                    story="s",
                    chunks=[],
                )
            ],
            {"uni-x"},
        )

    monkeypatch.setattr(matching, "_compute_path_and_candidates", fake_compute)
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    monkeypatch.setattr(
        matching,
        "rank_candidates",
        lambda llm, student, candidates: _async_return(
            RankingResult(
                opening_message="",
                ranked_candidates=[
                    RankedCandidate(
                        alumni_id="alm-x",
                        source="alumni",
                        master_university_id="uni-x",
                        university_name="Uni X",
                        rank=1,
                        justification="ok",
                    )
                ],
                closing_advice="",
            )
        ),
    )
    # this scenario's real result has exactly 1 candidate -- _finalize now
    # runs a real near-miss search for that case (THIN_RESULT_CANDIDATE_COUNT),
    # incidental to what this test actually verifies (cache-hit dedup).
    monkeypatch.setattr(matching, "_embed_query", _fake_embed_query)
    monkeypatch.setattr(
        matching, "_find_near_miss_universities", lambda *a, **kw: _async_return([])
    )

    async def _scenario() -> None:
        redis = Redis.from_url(RealSettings().redis_url)
        key = matching.search_cache.cache_key(
            student.model_dump_json(exclude=matching.search_cache.FIELDS_NOT_IN_KEY)
        )
        # Pre-clean, not just post-clean: this fixture's core fields
        # (Computer Science/BSc/masters/low) are common, realistic demo
        # data -- a real live call against this same dev Redis (e.g. a
        # manual /matching/search or /crm/matches test) can leave a real
        # cache entry under this exact key, which would make the FIRST
        # call below a false cache hit too, undercounting call_count.
        await redis.delete(key, "univ:uni-x:index")
        try:
            await search(engine=object(), settings=_FakeSettings(), redis=redis, student=student)  # type: ignore[arg-type]
            await search(engine=object(), settings=_FakeSettings(), redis=redis, student=student)  # type: ignore[arg-type]
        finally:
            await redis.delete(key, "univ:uni-x:index")
            await redis.aclose()

    asyncio.run(_scenario())

    assert call_count["n"] == 1  # the second call was a real cache hit, not a recompute


# ── _finalize -- never lose already-fetched candidates over an LLM failure ──


def test_finalize_returns_no_match_for_empty_candidates() -> None:
    result = asyncio.run(
        matching._finalize(object(), _FakeSettings(), _student(), "alumni_precedent", [])  # type: ignore[arg-type]
    )
    assert result == MatchResult(path="no_match", message=matching.NO_MATCH_MESSAGE)


def test_finalize_returns_unranked_candidates_when_reasoning_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    monkeypatch.setattr(matching, "_embed_query", _fake_embed_query)
    monkeypatch.setattr(
        matching, "_find_near_miss_universities", lambda *a, **kw: _async_return([])
    )

    async def _fake_rank(
        llm: object, student: object, candidates: list[CandidateInput]
    ) -> list[RankedCandidate]:
        raise MatchReasoningError("rate limited")

    monkeypatch.setattr(matching, "rank_candidates", _fake_rank)
    candidates = [
        CandidateInput(
            index=0,
            alumni_id="alm-x",
            source="alumni",
            master_university_id="uni-x",
            university_name="Uni X",
            story="s",
            chunks=[],
        )
    ]

    result = asyncio.run(
        matching._finalize(object(), _FakeSettings(), _student(), "alumni_precedent", candidates)  # type: ignore[arg-type]
    )

    assert result.path == "alumni_precedent"
    assert result.reasoning_error == "rate limited"
    assert result.ranked_candidates[0].alumni_id == "alm-x"
    assert result.ranked_candidates[0].university_name == "Uni X"


def test_finalize_threads_data_quality_note_from_ranking_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # roadmap.md §9.17: sourced from the SAME reasoning call as
    # ranked_candidates -- confirms MatchResult actually carries it, not
    # just RankingResult itself (already covered in test_matching_reasoning.py)
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    monkeypatch.setattr(matching, "_embed_query", _fake_embed_query)
    monkeypatch.setattr(
        matching, "_find_near_miss_universities", lambda *a, **kw: _async_return([])
    )
    monkeypatch.setattr(
        matching,
        "rank_candidates",
        lambda llm, student, candidates: _async_return(
            RankingResult(
                opening_message="Hi.",
                ranked_candidates=[],
                closing_advice="Bye.",
                data_quality_note="Some of the information in your profile doesn't look valid.",
            )
        ),
    )
    candidates = [
        CandidateInput(
            index=0,
            alumni_id="alm-x",
            source="alumni",
            master_university_id="uni-x",
            university_name="Uni X",
            story="s",
            chunks=[],
        )
    ]

    result = asyncio.run(
        matching._finalize(object(), _FakeSettings(), _student(), "alumni_precedent", candidates)  # type: ignore[arg-type]
    )

    assert result.data_quality_note == "Some of the information in your profile doesn't look valid."


def test_finalize_data_quality_note_defaults_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    monkeypatch.setattr(matching, "_embed_query", _fake_embed_query)
    monkeypatch.setattr(
        matching, "_find_near_miss_universities", lambda *a, **kw: _async_return([])
    )
    monkeypatch.setattr(
        matching,
        "rank_candidates",
        lambda llm, student, candidates: _async_return(
            RankingResult(opening_message="Hi.", ranked_candidates=[], closing_advice="Bye.")
        ),
    )
    candidates = [
        CandidateInput(
            index=0,
            alumni_id="alm-x",
            source="alumni",
            master_university_id="uni-x",
            university_name="Uni X",
            story="s",
            chunks=[],
        )
    ]

    result = asyncio.run(
        matching._finalize(object(), _FakeSettings(), _student(), "alumni_precedent", candidates)  # type: ignore[arg-type]
    )

    assert result.data_quality_note is None


# ── _finalize -- THIN_RESULT_CANDIDATE_COUNT extension: a real result this
# thin also gets near-miss advice, not just a true no_match ──


def test_finalize_populates_improvement_advice_for_a_single_candidate_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
    monkeypatch.setattr(matching, "_embed_query", _fake_embed_query)
    monkeypatch.setattr(
        matching,
        "rank_candidates",
        lambda llm, student, candidates: _async_return(
            RankingResult(
                opening_message="",
                ranked_candidates=[
                    RankedCandidate(
                        alumni_id=None,
                        master_university_id="uni-x",
                        university_name="Uni X",
                        rank=1,
                        justification="Good fit.",
                    )
                ],
                closing_advice="",
            )
        ),
    )
    near_miss = NearMissUniversity(
        master_university_id="uni-close",
        university_name="Close Uni",
        apply_url=None,
        gaps=[NearMissGap(field="cgpa", required=80.0, student_has=75.0, gap_fraction=0.0625)],
    )
    captured_exclude: dict[str, Any] = {}

    def _fake_find_near_miss(engine, settings, student, query_embedding, exclude_university_ids):
        captured_exclude["ids"] = exclude_university_ids
        return _async_return([near_miss])

    monkeypatch.setattr(matching, "_find_near_miss_universities", _fake_find_near_miss)
    monkeypatch.setattr(
        matching,
        "generate_improvement_advice",
        lambda llm, student, near_misses: _async_return(
            SimpleNamespace(advice="Close Uni is within reach if your grade rises a bit.")
        ),
    )
    candidates = [
        CandidateInput(
            index=0,
            alumni_id=None,
            master_university_id="uni-x",
            university_name="Uni X",
            story=None,
            chunks=[],
        )
    ]

    result = asyncio.run(
        matching._finalize(object(), _FakeSettings(), _student(), "university_fallback", candidates)  # type: ignore[arg-type]
    )

    assert result.improvement_advice == "Close Uni is within reach if your grade rises a bit."
    # the already-found real candidate must never be re-suggested as its own near-miss
    assert captured_exclude["ids"] == {"uni-x"}


def test_finalize_leaves_improvement_advice_none_for_a_multi_candidate_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())

    def _fail_if_called(*args: object, **kwargs: object) -> Any:
        raise AssertionError("_find_near_miss_universities must not run for a non-thin result")

    monkeypatch.setattr(matching, "_find_near_miss_universities", _fail_if_called)
    monkeypatch.setattr(
        matching,
        "rank_candidates",
        lambda llm, student, candidates: _async_return(
            RankingResult(
                opening_message="",
                ranked_candidates=[
                    RankedCandidate(
                        alumni_id=None,
                        master_university_id=c.master_university_id,
                        university_name=c.university_name,
                        rank=i + 1,
                        justification="Good fit.",
                    )
                    for i, c in enumerate(candidates)
                ],
                closing_advice="",
            )
        ),
    )
    candidates = [
        CandidateInput(
            index=0,
            alumni_id=None,
            master_university_id="uni-x",
            university_name="Uni X",
            story=None,
            chunks=[],
        ),
        CandidateInput(
            index=1,
            alumni_id=None,
            master_university_id="uni-y",
            university_name="Uni Y",
            story=None,
            chunks=[],
        ),
    ]

    result = asyncio.run(
        matching._finalize(object(), _FakeSettings(), _student(), "university_fallback", candidates)  # type: ignore[arg-type]
    )

    assert result.improvement_advice is None


# ── select_depth ──


def _depth_result() -> MatchResult:
    return MatchResult(
        path="university_fallback",
        opening_message="deep opening",
        opening_message_shallow="shallow opening",
        closing_advice="deep closing",
        closing_advice_shallow="shallow closing",
        ranked_candidates=[
            RankedCandidate(
                master_university_id="uni-a",
                university_name="Uni A",
                rank=1,
                justification="deep justification",
                justification_shallow="shallow justification",
            )
        ],
    )


def test_select_depth_shallow_swaps_in_the_shallow_fields() -> None:
    shallow = select_depth(_depth_result(), "shallow")

    assert shallow.opening_message == "shallow opening"
    assert shallow.closing_advice == "shallow closing"
    assert shallow.ranked_candidates[0].justification == "shallow justification"
    # the _shallow sibling fields are nulled out of the returned copy --
    # the wire payload carries one depth, not both
    assert shallow.opening_message_shallow is None
    assert shallow.closing_advice_shallow is None
    assert shallow.ranked_candidates[0].justification_shallow == ""


def test_select_depth_deep_keeps_the_deep_fields_and_nulls_the_siblings() -> None:
    deep = select_depth(_depth_result(), "deep")

    assert deep.opening_message == "deep opening"
    assert deep.closing_advice == "deep closing"
    assert deep.ranked_candidates[0].justification == "deep justification"
    assert deep.opening_message_shallow is None
    assert deep.closing_advice_shallow is None
    assert deep.ranked_candidates[0].justification_shallow == ""


def test_select_depth_shallow_falls_back_to_deep_when_no_shallow_variant_exists() -> None:
    # the true no_match/thin-result advisor path never populates a shallow
    # variant -- select_depth must fall back to the deep value rather than
    # returning an empty string, so a no_match response reads identically
    # regardless of caller depth.
    result = MatchResult(
        path="no_match",
        message="none found",
        opening_message="advisor opening",
        closing_advice="advisor closing",
    )

    shallow = select_depth(result, "shallow")

    assert shallow.opening_message == "advisor opening"
    assert shallow.closing_advice == "advisor closing"


# ── route ──


def test_search_route_returns_result(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_search(
        engine: object, settings: object, redis: object, payload: StudentProfilePayload
    ) -> MatchResult:
        return MatchResult(path="no_match", message="none found")

    monkeypatch.setattr("app.api.routes.matching.search", fake_search)

    with TestClient(app) as client:
        response = client.post("/matching/search", json=_CORE_FIELDS)

    assert response.status_code == 200
    assert response.json()["path"] == "no_match"


def test_search_route_returns_504_when_the_search_exceeds_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_search(
        engine: object, settings: object, redis: object, payload: StudentProfilePayload
    ) -> MatchResult:
        await asyncio.sleep(5)
        return MatchResult(path="no_match", message="never reached")

    persisted: list[object] = []

    async def fake_persist(*args: object) -> None:
        persisted.append(args)

    monkeypatch.setattr("app.api.routes.matching.search", slow_search)
    monkeypatch.setattr("app.api.routes.matching.persist_ai_response", fake_persist)
    monkeypatch.setattr(get_settings(), "matching_search_timeout_seconds", 0.05)

    with TestClient(app) as client:
        response = client.post(
            "/matching/search", json={**_CORE_FIELDS, "submission_id": "sub-timeouttest1"}
        )

    assert response.status_code == 504
    assert "too long" in response.json()["detail"]
    assert persisted == []  # nothing is saved for a search that never finished


def test_search_route_does_not_time_out_a_search_inside_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def quick_search(
        engine: object, settings: object, redis: object, payload: StudentProfilePayload
    ) -> MatchResult:
        await asyncio.sleep(0.01)
        return MatchResult(path="no_match", message="none found")

    monkeypatch.setattr("app.api.routes.matching.search", quick_search)
    monkeypatch.setattr(get_settings(), "matching_search_timeout_seconds", 5.0)

    with TestClient(app) as client:
        response = client.post("/matching/search", json=_CORE_FIELDS)

    assert response.status_code == 200


def test_search_route_rejects_invalid_payload() -> None:
    with TestClient(app) as client:
        response = client.post("/matching/search", json={})
    assert response.status_code == 422


# ── shallow/deep depth split (2026-10, replacing the Sprint 8/9.x
# email-OTP unlock): the HARD boundary between full persistence and the
# SHALLOW HTTP response /matching/search always returns -- required
# verification per the approved design: a real assertion on the RAW
# response body, not a UI-rendering check. ──────────────────────────────


_SHALLOW_JUSTIFICATION_1 = "SHALLOW_JUSTIFICATION_UNI_A_ZQX9"
_DEEP_JUSTIFICATION_1 = "DEEP_JUSTIFICATION_UNI_A_ZQX9"
_SHALLOW_JUSTIFICATION_2 = "SHALLOW_JUSTIFICATION_UNI_B_ZQX9"
_DEEP_JUSTIFICATION_2 = "DEEP_JUSTIFICATION_UNI_B_ZQX9"
_SHALLOW_OPENING = "SHALLOW_OPENING_ZQX9"
_DEEP_OPENING = "DEEP_OPENING_ZQX9"
_SHALLOW_CLOSING = "SHALLOW_CLOSING_ZQX9"
_DEEP_CLOSING = "DEEP_CLOSING_ZQX9"
_SECRET_IMPROVEMENT_ADVICE = "SECRET_IMPROVEMENT_ADVICE_ZQX9"
_SECRET_DATA_QUALITY_NOTE = "SECRET_DATA_QUALITY_NOTE_ZQX9"


def _full_secret_result() -> MatchResult:
    return MatchResult(
        path="university_fallback",
        opening_message=_DEEP_OPENING,
        opening_message_shallow=_SHALLOW_OPENING,
        closing_advice=_DEEP_CLOSING,
        closing_advice_shallow=_SHALLOW_CLOSING,
        improvement_advice=_SECRET_IMPROVEMENT_ADVICE,
        data_quality_note=_SECRET_DATA_QUALITY_NOTE,
        ranked_candidates=[
            RankedCandidate(
                master_university_id="uni-a",
                university_name="Uni A",
                rank=1,
                justification=_DEEP_JUSTIFICATION_1,
                justification_shallow=_SHALLOW_JUSTIFICATION_1,
                apply_url="https://uni-a.example.com/apply",
                meets_threshold=True,
            ),
            RankedCandidate(
                master_university_id="uni-b",
                university_name="Uni B",
                rank=2,
                justification=_DEEP_JUSTIFICATION_2,
                justification_shallow=_SHALLOW_JUSTIFICATION_2,
                meets_threshold=False,
            ),
        ],
    )


def _patch_search_route(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    async def fake_search(
        engine: object, settings: object, redis: object, payload: StudentProfilePayload
    ) -> MatchResult:
        return _full_secret_result()

    async def fake_persist_ai_response(
        engine: object, submission_id: str, response_json: str
    ) -> None:
        # Captures exactly what was queued for Postgres -- proves the
        # persisted payload is the FULL (deep) result, independent of
        # whatever the HTTP response body ends up containing.
        captured["persisted_submission_id"] = submission_id
        captured["persisted_response_json"] = response_json

    monkeypatch.setattr("app.api.routes.matching.search", fake_search)
    monkeypatch.setattr("app.api.routes.matching.persist_ai_response", fake_persist_ai_response)
    return captured


def test_search_route_returns_shallow_depth_and_persists_the_full_deep_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_search_route(monkeypatch)

    with TestClient(app) as client:
        response = client.post(
            "/matching/search", json={**_CORE_FIELDS, "submission_id": "sub-depthtest001"}
        )

    assert response.status_code == 200
    body_text = response.text

    # The real assertion: none of the DEEP content is anywhere in the raw
    # response body -- not just absent from wherever the UI happens to
    # render it. A substring search of the whole body, not a parsed-field
    # check, so this also catches a deep value leaking into some OTHER
    # field by mistake.
    for secret in (
        _DEEP_JUSTIFICATION_1,
        _DEEP_JUSTIFICATION_2,
        _DEEP_OPENING,
        _DEEP_CLOSING,
    ):
        assert secret not in body_text

    parsed = response.json()
    # every real candidate shows, always -- no locking/hiding by count
    assert len(parsed["ranked_candidates"]) == 2
    assert parsed["ranked_candidates"][0]["university_name"] == "Uni A"
    assert parsed["ranked_candidates"][0]["justification"] == _SHALLOW_JUSTIFICATION_1
    assert parsed["ranked_candidates"][1]["university_name"] == "Uni B"
    assert parsed["ranked_candidates"][1]["justification"] == _SHALLOW_JUSTIFICATION_2
    assert parsed["opening_message"] == _SHALLOW_OPENING
    assert parsed["closing_advice"] == _SHALLOW_CLOSING
    # improvement_advice/data_quality_note are single-depth -- still visible
    assert parsed["improvement_advice"] == _SECRET_IMPROVEMENT_ADVICE
    assert parsed["data_quality_note"] == _SECRET_DATA_QUALITY_NOTE

    # THE hard-constraint proof: Postgres persistence received the FULL,
    # deep result -- never the shallow copy the browser received above.
    assert captured["persisted_submission_id"] == "sub-depthtest001"
    for secret in (_DEEP_JUSTIFICATION_1, _DEEP_JUSTIFICATION_2, _DEEP_OPENING, _DEEP_CLOSING):
        assert secret in captured["persisted_response_json"]


def test_search_route_without_submission_id_still_returns_shallow_depth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No submission_id means nothing to persist against (mirrors the
    # existing persist_ai_response guard) -- depth selection is unaffected
    # either way, since it no longer depends on any session/verify state.
    async def fake_search(
        engine: object, settings: object, redis: object, payload: StudentProfilePayload
    ) -> MatchResult:
        return _full_secret_result()

    monkeypatch.setattr("app.api.routes.matching.search", fake_search)

    with TestClient(app) as client:
        response = client.post("/matching/search", json=_CORE_FIELDS)

    assert response.status_code == 200
    parsed = response.json()
    assert parsed["opening_message"] == _SHALLOW_OPENING
    assert parsed["closing_advice"] == _SHALLOW_CLOSING
    assert len(parsed["ranked_candidates"]) == 2


def test_build_fallback_candidates_fetches_chunks_concurrently_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    async def slow_chunks(engine, settings, embedding, uid, student):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0.3)
        return [f"chunk-{uid}"]

    monkeypatch.setattr(matching, "_fetch_grounding_chunks", slow_chunks)
    top = [("u1", 0.9, True), ("u2", 0.8, False), ("u3", 0.7, False), ("u4", 0.6, False)]
    pool = {uid: (f"Name {uid}", None, None) for uid, _s, _m in top}

    started = time.perf_counter()
    result = asyncio.run(
        matching._build_fallback_candidates(
            None, None, [0.0], top, pool, _student(), start_index=2  # type: ignore[arg-type]
        )
    )
    elapsed = time.perf_counter() - started

    # 4 fetches x 0.3s one-after-another would be 1.2s; concurrent is ~0.3s
    assert elapsed < 0.9
    assert [c.master_university_id for c in result] == ["u1", "u2", "u3", "u4"]
    assert [c.index for c in result] == [2, 3, 4, 5]
    assert [c.chunks for c in result] == [["chunk-u1"], ["chunk-u2"], ["chunk-u3"], ["chunk-u4"]]
    assert [c.meets_threshold for c in result] == [True, False, False, False]


def test_embed_query_is_memoized_per_text_and_never_caches_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    fail_next = [False]

    class _FakeEmbedder:
        async def embed_batch(self, texts: list[str], task_type: str) -> list[list[float]]:
            calls.append(texts[0])
            if fail_next[0]:
                raise RuntimeError("embed down")
            return [[float(len(texts[0])), 1.0]]

    monkeypatch.setattr(matching_retrieval, "get_shared_embedder", lambda settings: _FakeEmbedder())
    matching_retrieval._embed_query_cache.clear()
    settings = SimpleNamespace(gemini_embed_model="m1")

    async def run() -> None:
        first = await matching_retrieval._embed_query(settings, "same text")  # type: ignore[arg-type]
        second = await matching_retrieval._embed_query(settings, "same text")  # type: ignore[arg-type]
        assert first == second
        first.append(99.0)  # mutating a returned list must not corrupt the cache
        assert await matching_retrieval._embed_query(settings, "same text") == second  # type: ignore[arg-type]
        await matching_retrieval._embed_query(settings, "other text")  # type: ignore[arg-type]
        await matching_retrieval._embed_query(  # type: ignore[arg-type]
            SimpleNamespace(gemini_embed_model="m2"), "same text"
        )
        fail_next[0] = True
        for _ in range(2):  # a failure is not cached: both attempts reach the embedder
            with pytest.raises(RuntimeError):
                await matching_retrieval._embed_query(settings, "broken")  # type: ignore[arg-type]

    asyncio.run(run())
    assert calls == ["same text", "other text", "same text", "broken", "broken"]
    matching_retrieval._embed_query_cache.clear()
