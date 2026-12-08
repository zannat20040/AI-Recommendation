"""Near-miss advisor mode (no_match only) -- real, deterministic gap
computation. The LLM (matching_advisor.generate_improvement_advice) never
calculates or infers a gap; it only ever phrases the real numbers computed
here."""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.matching_advisor import NearMissGap, NearMissUniversity
from app.services.matching_constants import NEAR_MISS_MAX_CANDIDATES
from app.services.matching_filters import _fixed_constraint_predicates
from app.services.matching_retrieval import _query_universities_raw_sync, in_query_thread
from app.services.widget import StudentProfilePayload

logger = logging.getLogger(__name__)


def _cgpa_gap(
    student: StudentProfilePayload, min_cgpa_required: float | None
) -> NearMissGap | None:
    """Same ambiguous-scale handling as _academic_requirement_predicates:
    only ever a real, computable gap when min_cgpa_required is
    unambiguously a percentage scale (>10) -- a <=10 value could be on any
    of several real scales (4.0/5.0/10.0), and guessing which one risks
    reporting a fabricated gap. None means "no real gap to report," not
    "gap is zero.\" """
    if min_cgpa_required is None or min_cgpa_required <= 10 or student.cgpa is None:
        return None
    student_pct = (student.cgpa / student.cgpa_scale) * 100
    if student_pct >= min_cgpa_required:
        return None
    return NearMissGap(
        field="cgpa",
        required=min_cgpa_required,
        student_has=student_pct,
        gap_fraction=(min_cgpa_required - student_pct) / min_cgpa_required,
    )


def _ielts_gap(
    student: StudentProfilePayload, min_ielts_required: float | None
) -> NearMissGap | None:
    """Deliberate, same exact-test-type-only discipline as
    _academic_requirement_predicates's IELTS predicate: only ever compared
    when the student's own test IS ielts. No cross-test conversion table
    exists in this codebase (min_ielts_equivalent_required is a separate,
    unrelated field) -- a student who took PTE/TOEFL gets no ielts gap
    reported for a university that only states min_ielts_required, rather
    than the code guessing an equivalence."""
    if min_ielts_required is None or student.english_test is None:
        return None
    if student.english_test.test_type != "ielts":
        return None
    if student.english_test.score >= min_ielts_required:
        return None
    return NearMissGap(
        field="ielts",
        required=min_ielts_required,
        student_has=student.english_test.score,
        gap_fraction=(min_ielts_required - student.english_test.score) / min_ielts_required,
    )


def _pte_gap(student: StudentProfilePayload, min_pte_required: float | None) -> NearMissGap | None:
    """Same exact-test-type-only discipline as _ielts_gap -- a PTE
    requirement is never compared against an IELTS/TOEFL score, and never
    inferred via a cross-test equivalence."""
    if min_pte_required is None or student.english_test is None:
        return None
    if student.english_test.test_type != "pte":
        return None
    if student.english_test.score >= min_pte_required:
        return None
    return NearMissGap(
        field="pte",
        required=min_pte_required,
        student_has=student.english_test.score,
        gap_fraction=(min_pte_required - student.english_test.score) / min_pte_required,
    )


def _budget_gap(
    student: StudentProfilePayload, average_tuition_fee_annual_gbp: float | None
) -> NearMissGap | None:
    """A university whose yearly tuition is above the student's stated
    budget. None when either side is unknown (a NULL tuition or no budget
    given is "nothing to compare," never a gap) or when it fits. required =
    the university's tuition, student_has = the student's own budget, so
    gap_fraction reads the same way as every other gap here."""
    budget = student.budget_annual_gbp
    if budget is None or average_tuition_fee_annual_gbp is None:
        return None
    if average_tuition_fee_annual_gbp <= budget:
        return None
    return NearMissGap(
        field="budget",
        required=average_tuition_fee_annual_gbp,
        student_has=budget,
        gap_fraction=(average_tuition_fee_annual_gbp - budget) / average_tuition_fee_annual_gbp,
    )


async def _fetch_near_miss_pool(
    engine: AsyncEngine, student: StudentProfilePayload, exclude_university_ids: set[str]
) -> dict[str, tuple[str, str | None, float | None, float | None, float | None, float | None]]:
    """Universities passing only country/visa -- deliberately NOT excluding
    on CGPA/IELTS or budget, so a real academic or budget gap can be
    computed instead of silently excluded (see _fixed_constraint_predicates
    vs _academic_requirement_predicates). Returns {master_university_id:
    (university_name, apply_url, min_cgpa_required, min_ielts_required,
    min_pte_required, average_tuition_fee_annual_gbp)}."""
    predicates, params = _fixed_constraint_predicates(student, alias="um", include_budget=False)
    where = " AND ".join(predicates) if predicates else "TRUE"
    sql = text(
        f"SELECT um.master_university_id, um.university_name, um.apply_url, "
        f"um.min_cgpa_required, um.min_ielts_required, um.min_pte_required, "
        f"um.average_tuition_fee_annual_gbp "
        f"FROM university_metadata um WHERE {where}"
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(sql, params)).all()
    return {
        row.master_university_id: (
            row.university_name,
            row.apply_url,
            row.min_cgpa_required,
            row.min_ielts_required,
            row.min_pte_required,
            row.average_tuition_fee_annual_gbp,
        )
        for row in rows
        if row.master_university_id not in exclude_university_ids
    }


async def _find_near_miss_universities(
    engine: AsyncEngine,
    settings: Settings,
    student: StudentProfilePayload,
    query_embedding: list[float],
    exclude_university_ids: set[str],
) -> list[NearMissUniversity]:
    """Real, deterministic near-miss discovery for the no_match advisor
    path -- never inferred by the LLM. A near-miss university can carry
    either or both real gap types:
    1. Academic requirement gaps (cgpa/ielts/pte) and a budget gap (yearly
       tuition above the student's stated budget) -- computed directly from
       real university_metadata values against the student's own real
       numbers (_cgpa_gap/_ielts_gap/_pte_gap/_budget_gap above).
    2. A content_match_score gap -- the same real vector search the normal
       fallback path runs, but surfacing a university whose real best score
       sits under university_match_threshold instead of discarding it (real
       finding, 2026-07-31: most real no_match cases in this dataset are
       this kind, not an academic-requirement gap -- see docs/roadmap.md).

    Only called from the true no_match branch, so a university with ZERO
    real gaps here cannot occur in practice: it would mean a university
    passing every constraint _hard_filter_universities also checks, with a
    real score already >= threshold -- which would have already produced a
    non-empty top_universities result upstream. The `if gaps` guard below is
    a defensive safety net, not something expected to ever trigger.

    Ranked by each university's WORST (largest) real gap_fraction across its
    failing dimensions, ascending -- the smallest real bottleneck first,
    i.e. most achievable. Capped at NEAR_MISS_MAX_CANDIDATES, not fewer if
    more are genuinely close."""
    pool = await _fetch_near_miss_pool(engine, student, exclude_university_ids)
    if not pool:
        logger.info("near-miss search: 0 universities pass fixed constraints")
        return []

    raw_matches = await in_query_thread(
        _query_universities_raw_sync, settings, query_embedding, list(pool.keys())
    )
    best_by_university: dict[str, float] = {}
    for match in raw_matches:
        uid = match.metadata.get("master_university_id") if match.metadata else None
        if uid is None:
            continue
        if uid not in best_by_university or match.score > best_by_university[uid]:
            best_by_university[uid] = match.score

    near_misses: list[NearMissUniversity] = []
    for uid, (name, apply_url, min_cgpa, min_ielts, min_pte, tuition) in pool.items():
        gaps = [
            gap
            for gap in (
                _cgpa_gap(student, min_cgpa),
                _ielts_gap(student, min_ielts),
                _pte_gap(student, min_pte),
                _budget_gap(student, tuition),
            )
            if gap is not None
        ]
        score = best_by_university.get(uid)
        if score is not None and score < settings.university_match_threshold:
            gaps.append(
                NearMissGap(
                    field="content_match_score",
                    required=settings.university_match_threshold,
                    student_has=score,
                    gap_fraction=(settings.university_match_threshold - score)
                    / settings.university_match_threshold,
                )
            )
        if gaps:
            near_misses.append(
                NearMissUniversity(
                    master_university_id=uid, university_name=name, apply_url=apply_url, gaps=gaps
                )
            )

    near_misses.sort(key=lambda u: max(g.gap_fraction for g in u.gaps))
    result = near_misses[:NEAR_MISS_MAX_CANDIDATES]
    logger.info(
        "near-miss search: %d pass fixed constraints, %d with a real computable gap, "
        "returning %d (capped at %d)",
        len(pool),
        len(near_misses),
        len(result),
        NEAR_MISS_MAX_CANDIDATES,
    )
    return result
