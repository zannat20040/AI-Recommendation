"""Stage 1's 4-category matrix: all four categories are evaluated
independently from the raw profile and combined -- never routed to a
single category exclusively (CLAUDE.md; roadmap.md 9.6).
"""

from app.services.widget_schema import (
    CategoryAResult,
    CategoryBResult,
    CategoryCResult,
    CategoryDResult,
    CategoryLetter,
    CategoryMatrixResult,
    EnglishResolution,
    StudentProfilePayload,
)


def _evaluate_category_a(profile: StudentProfilePayload) -> CategoryAResult:
    complete = (
        profile.english_test is not None
        and profile.budget_annual_gbp is not None
        and bool(profile.preferred_countries)
    )
    return CategoryAResult(applies=complete)


def _evaluate_category_b(profile: StudentProfilePayload) -> CategoryBResult:
    if profile.english_test is not None:
        return CategoryBResult(applies=False)
    resolution: EnglishResolution
    if profile.previous_education_fully_english:
        resolution = "waived"
    elif profile.moi_accepted:
        resolution = "moi_accepted"
    else:
        resolution = "conditional_admission_pathway"
    return CategoryBResult(applies=True, resolution=resolution)


def _evaluate_category_c(profile: StudentProfilePayload) -> CategoryCResult:
    missing_budget = profile.budget_annual_gbp is None
    missing_country = not profile.preferred_countries
    applies = missing_budget or missing_country
    return CategoryCResult(
        applies=applies,
        missing_budget=missing_budget,
        missing_country=missing_country,
        provided_budget_annual_gbp=profile.budget_annual_gbp,
        provided_countries=list(profile.preferred_countries),
        budget_brackets=["high", "moderate", "low_no_tuition"] if missing_budget else [],
    )


def _evaluate_category_d(profile: StudentProfilePayload) -> CategoryDResult:
    applies = bool(profile.visa_rejection_history)
    return CategoryDResult(
        applies=applies,
        negative_filter_countries=list(profile.visa_rejection_history) if applies else [],
    )


def evaluate_category_matrix(profile: StudentProfilePayload) -> CategoryMatrixResult:
    """All four categories are evaluated independently from the raw
    profile -- never derived from one another -- and combined. A profile
    can, and often will, match more than one at once (e.g. B+D: missing
    English score AND a visa rejection); routing to only the first match
    and stopping is the exact bug roadmap.md 9.6 calls out."""
    a = _evaluate_category_a(profile)
    b = _evaluate_category_b(profile)
    c = _evaluate_category_c(profile)
    d = _evaluate_category_d(profile)
    assigned: list[CategoryLetter] = []
    if a.applies:
        assigned.append("A")
    if b.applies:
        assigned.append("B")
    if c.applies:
        assigned.append("C")
    if d.applies:
        assigned.append("D")
    return CategoryMatrixResult(
        category_a=a, category_b=b, category_c=c, category_d=d, assigned_categories=assigned
    )
