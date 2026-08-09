"""Fix 2 (2026-07-31): real alumni-candidate closeness check, replacing the
previous unconditional meets_threshold=True for every alumni-backed
candidate. Real, confirmed trust/safety gap: the vector-similarity score
that gates alumni_precedent is computed from _query_text()'s major/degree-
level/country/nationality TEXT -- CGPA/grade is never part of that text, so
clearing the semantic bar has never meant "this student's real credentials
resemble this alumnus's." These functions are the real, additive check on
top of that existing bar, never a replacement for it."""

from app.services.matching_constants import (
    ALUMNI_CGPA_CLOSENESS_MARGIN_PCT,
    ALUMNI_ENGLISH_CLOSENESS_MARGIN,
)
from app.services.widget import StudentProfilePayload


def _infer_cgpa_percentage(cgpa: float) -> float:
    """alumni_cgpa has no stored scale (see this module's constants-block
    comment above) -- rather than guess an arbitrary one, this picks the
    SMALLEST scale from the platform's own already-recognized closed set
    (CgpaScale: 4.0/5.0/10.0/100.0 -- widget.py) that the raw value fits
    under: 3.6 -> 4.0 scale (90%), 8.5 -> 10.0 scale (85%), 72 -> 100.0
    scale (72%). Not perfectly certain (a 3.6 COULD genuinely be a 5.0-scale
    value in some real systems) -- but grounded in scales this platform
    already models, not an invented one, and this only ever feeds a soft
    tone-calibration signal (meets_threshold), never a hard filter or a raw
    number shown to the student."""
    for scale in (4.0, 5.0, 10.0, 100.0):
        if cgpa <= scale:
            return (cgpa / scale) * 100
    return cgpa  # unreachable in practice -- the SQL defensive check already bounds this to <=100


def _alumni_cgpa_is_close(student: StudentProfilePayload, alumni_cgpa: float | None) -> bool:
    """False whenever either side's real numeric CGPA is missing -- a
    missing value is "cannot confirm closeness," never treated as
    automatically close. alumni_cgpa's own validity (not garbage) is
    already SQL-guaranteed by _alumni_row_predicates' defensive BETWEEN 0
    AND 100 check before a row ever reaches this function; only presence
    and closeness are decided here. A qualitative-only alumni_grade_
    descriptor (no numeric alumni_cgpa) or a qualitative-only student
    grade_descriptor genuinely cannot be compared numerically -- no
    cross-system grade crosswalk exists anywhere in this codebase, and
    inventing one here would be exactly the kind of silent, ungrounded
    guess this fix exists to remove. Those cases fall through to False --
    the honest, conservative direction to err on."""
    if alumni_cgpa is None or student.cgpa is None:
        return False
    student_pct = (student.cgpa / student.cgpa_scale) * 100
    alumni_pct = _infer_cgpa_percentage(alumni_cgpa)
    return student_pct >= alumni_pct - ALUMNI_CGPA_CLOSENESS_MARGIN_PCT


def _prior_recommendation_cgpa_is_close(
    student: StudentProfilePayload, prior_cgpa_percentage: float | None
) -> bool:
    """Same real margin and comparison as _alumni_cgpa_is_close (reused,
    not duplicated: ALUMNI_CGPA_CLOSENESS_MARGIN_PCT), but WITHOUT
    _infer_cgpa_percentage's scale-guessing step -- approved_recommendations
    stores an already-normalized percentage, computed at corpus-write time
    from the source student's own real, KNOWN cgpa_scale
    (student_submissions.cgpa_scale). alumni_cgpa has no stored scale at
    all, which is the ONLY reason _infer_cgpa_percentage's guess exists;
    reusing that guess here would be strictly worse than the real data
    already available, not genuine code reuse."""
    if prior_cgpa_percentage is None or student.cgpa is None:
        return False
    student_pct = (student.cgpa / student.cgpa_scale) * 100
    return student_pct >= prior_cgpa_percentage - ALUMNI_CGPA_CLOSENESS_MARGIN_PCT


def _alumni_english_is_close(
    student: StudentProfilePayload,
    alumni_english_test_type: str | None,
    alumni_english_test_score: float | None,
) -> bool:
    """True whenever this dimension simply doesn't apply -- either side
    lacks a real, same-test-type score to compare, so English never
    independently vetoes a match it has no real data for (the CGPA check
    above remains the primary gate in that case). False ONLY when both
    sides genuinely HAVE a same-type test and the student's real score
    sits meaningfully below the alumnus's -- same exact-test-type-only
    discipline as _ielts_gap/_pte_gap, never a cross-test conversion."""
    if alumni_english_test_type is None or alumni_english_test_score is None:
        return True
    if student.english_test is None or student.english_test.test_type != alumni_english_test_type:
        return True
    margin = ALUMNI_ENGLISH_CLOSENESS_MARGIN.get(alumni_english_test_type)
    if margin is None:
        return True  # 'other' test type -- no real published scale to compare against
    return student.english_test.score >= alumni_english_test_score - margin


def _alumni_meets_threshold(
    student: StudentProfilePayload,
    alumni_cgpa: float | None,
    alumni_english_test_type: str | None,
    alumni_english_test_score: float | None,
) -> bool:
    """Fix 2 (2026-07-31): the real, additive check replacing the previous
    unconditional True for every alumni-backed candidate. True only when
    the student's own real academic profile is genuinely close to THIS
    alumnus's -- CGPA/grade closeness is the primary gate; English test
    closeness (when both sides have a comparable score) can independently
    veto it, but its absence never does."""
    return _alumni_cgpa_is_close(student, alumni_cgpa) and _alumni_english_is_close(
        student, alumni_english_test_type, alumni_english_test_score
    )


def _prior_recommendation_meets_threshold(
    student: StudentProfilePayload,
    prior_cgpa_percentage: float | None,
    prior_english_test_type: str | None,
    prior_english_test_score: float | None,
) -> bool:
    """The approved-recommendation tier's own real closeness check --
    _prior_recommendation_cgpa_is_close (above) for CGPA, and
    _alumni_english_is_close REUSED DIRECTLY (unchanged, zero adaptation
    needed: it's already generic over "some other real person's English
    test data," not alumni-specific in its actual logic despite the
    function name) for the English dimension. Same AND-combination as
    _alumni_meets_threshold -- CGPA closeness is the primary gate; English
    closeness (only when both sides have a comparable score) can
    independently veto it, but its absence never does."""
    return _prior_recommendation_cgpa_is_close(
        student, prior_cgpa_percentage
    ) and _alumni_english_is_close(student, prior_english_test_type, prior_english_test_score)
