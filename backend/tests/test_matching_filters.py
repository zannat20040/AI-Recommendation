"""Unit tests for app/services/matching_filters.py's pure functions --
alumnus_meets_current_requirements specifically (2026-10): a real, live
comparison of an alumnus's own stated CGPA/English score against the
university's CURRENT requirement minimums, computed fresh on every
matching request so an alumnus whose own numbers no longer clear a
since-tightened bar doesn't silently read as unconditional evidence.

The real-Postgres hard-filter query itself (_hard_filter_alumni_candidates)
is covered separately in test_matching_filters_smoke.py -- this file is
pure-function logic only, no DB needed.
"""

from app.services.matching_filters import alumnus_meets_current_requirements


def test_returns_none_when_nothing_is_evaluable() -> None:
    assert alumnus_meets_current_requirements(None, None, None, None, None, None) is None


def test_cgpa_below_percentage_requirement_fails() -> None:
    # both sides unambiguously percentage-scale (>10)
    assert alumnus_meets_current_requirements(58.0, None, None, 65.0, None, None) is False


def test_cgpa_above_percentage_requirement_passes() -> None:
    assert alumnus_meets_current_requirements(70.0, None, None, 65.0, None, None) is True


def test_cgpa_on_a_plain_gpa_scale_is_never_compared() -> None:
    # alumni_cgpa=3.5 on a 4.0 scale vs. min_cgpa_required=3.0 -- both <=10,
    # genuinely ambiguous (could be 4.0/5.0/10.0-scale GPA OR a very low
    # percentage) -- same "unconfirmed, don't filter" discipline
    # _academic_requirement_predicates already holds to for the student side.
    assert alumnus_meets_current_requirements(3.5, None, None, 3.0, None, None) is None


def test_min_cgpa_required_on_ambiguous_scale_is_never_compared() -> None:
    # alumni_cgpa is unambiguously a percentage (>10), but min_cgpa_required
    # is <=10 (ambiguous scale) -- still not evaluable.
    assert alumnus_meets_current_requirements(85.0, None, None, 6.5, None, None) is None


def test_ielts_below_requirement_fails() -> None:
    assert alumnus_meets_current_requirements(None, "ielts", 6.0, None, 6.5, None) is False


def test_ielts_above_requirement_passes() -> None:
    assert alumnus_meets_current_requirements(None, "ielts", 7.0, None, 6.5, None) is True


def test_pte_compared_against_min_pte_required_not_ielts() -> None:
    assert alumnus_meets_current_requirements(None, "pte", 55, None, 90, 60) is False
    assert alumnus_meets_current_requirements(None, "pte", 65, None, 90, 60) is True


def test_toefl_has_no_comparable_university_field_so_stays_unevaluated() -> None:
    # no min_toefl_required column exists anywhere in this schema -- never
    # guessed at via a cross-test conversion.
    assert alumnus_meets_current_requirements(None, "toefl", 100, None, 6.5, 60) is None


def test_other_test_type_has_no_comparable_field_so_stays_unevaluated() -> None:
    assert alumnus_meets_current_requirements(None, "other", 50, None, 6.5, 60) is None


def test_failing_on_either_dimension_fails_overall_even_if_the_other_passes() -> None:
    # strong CGPA, weak IELTS -- real case this exists for: an alumnus's
    # degree result doesn't expire, but a language-test-equivalent bar
    # rising still makes their own evidence a bad guarantee today.
    assert alumnus_meets_current_requirements(85.0, "ielts", 5.5, 65.0, 6.5, None) is False


def test_passing_on_the_only_evaluable_dimension_passes_overall() -> None:
    # CGPA evaluable and passes; English test type has no comparable field
    # (toefl) -- overall still counts as evaluated+passing, not unknown,
    # since at least one real dimension was checked and didn't fail.
    assert alumnus_meets_current_requirements(85.0, "toefl", 100, 65.0, 6.5, None) is True
