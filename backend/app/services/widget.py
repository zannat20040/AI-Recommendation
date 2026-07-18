"""Student widget intake: Stage 1 of the matching engine (roadmap.md Sprint 6).

Pydantic schema for the widget's chat-style intake, a minimum threshold
check that gates obviously-unusable submissions before classification, and
the 4-category matrix evaluator. All four categories are evaluated
independently from the raw profile and combined -- never routed to a
single category exclusively (CLAUDE.md; roadmap.md 9.6).

Stage 2 (the actual hard-filter + alumni/university search, roadmap.md
Sprint 7) is not implemented here -- this module only produces the
classification Stage 2 would consume.
"""

from typing import Literal

from pydantic import BaseModel, Field


class EnglishTestSchema(BaseModel):
    test_type: Literal["ielts", "pte", "toefl", "other"]
    score: float = Field(gt=0)


class WorkExperienceSchema(BaseModel):
    years: float = Field(ge=0)
    field: str | None = None
    publications_count: int = Field(default=0, ge=0)


class StudentProfilePayload(BaseModel):
    """The widget's chat-style intake, submitted once at the end of the
    question sequence. Core academic fields are required; everything else
    is an optional preference/circumstance field -- Categories B/C/D exist
    specifically to handle those when missing, not to reject on them (see
    evaluate_category_matrix below)."""

    # required core academic fields
    previous_major: str
    previous_degree_level: str  # free text (Diploma/BSc/MSc/...), not a closed enum --
    # matches alumni_previous_degree_level's convention elsewhere in this codebase
    cgpa: float
    cgpa_scale: Literal[4.0, 5.0, 10.0, 100.0] = 4.0
    desired_degree_level: str

    # optional preference / circumstance fields
    desired_course: str | None = None
    preferred_countries: list[str] = Field(default_factory=list)
    budget_annual_gbp: float | None = Field(default=None, ge=0)
    intake_preference: str | None = None
    english_test: EnglishTestSchema | None = None
    previous_education_fully_english: bool = False  # self-declared waiver signal;
    # only consulted by Category B when english_test is None -- never overrides
    # a real score
    moi_accepted: bool = False  # self-declared: has an accepted Medium of
    # Instruction letter; only consulted when english_test is None AND
    # previous_education_fully_english is False
    visa_rejection_history: list[str] = Field(default_factory=list)  # rejecting countries
    work_experience: WorkExperienceSchema | None = None


class ThresholdCheckResult(BaseModel):
    passed: bool
    problems: list[str] = Field(default_factory=list)


def check_minimum_threshold(profile: StudentProfilePayload) -> ThresholdCheckResult:
    """Sanity-checks the core academic fields in ways Pydantic's type
    system alone can't: a whitespace-only string is still a valid `str`,
    and a cgpa of 9 is still a valid `float` even against a 4.0 scale.
    Runs BEFORE the category matrix -- an incomplete or nonsensical core
    profile never reaches classification."""
    problems: list[str] = []
    if not profile.previous_major.strip():
        problems.append("previous_major is blank")
    if not profile.previous_degree_level.strip():
        problems.append("previous_degree_level is blank")
    if not profile.desired_degree_level.strip():
        problems.append("desired_degree_level is blank")
    if not (0 <= profile.cgpa <= profile.cgpa_scale):
        problems.append(f"cgpa {profile.cgpa} is out of range for a {profile.cgpa_scale} scale")
    return ThresholdCheckResult(passed=not problems, problems=problems)


CategoryLetter = Literal["A", "B", "C", "D"]
EnglishResolution = Literal["waived", "moi_accepted", "conditional_admission_pathway"]


class CategoryAResult(BaseModel):
    """All data needed for a plain hard filter is present -- no
    accommodation needed from B or C. Independent of D: a fully complete
    profile can still carry a visa rejection (see CategoryDResult)."""

    applies: bool


class CategoryBResult(BaseModel):
    """Fires when no English test score was submitted. Resolution order:
    previous_education_fully_english -> waived; else moi_accepted ->
    moi_accepted; else conditional_admission_pathway. Never invents a
    score."""

    applies: bool
    resolution: EnglishResolution | None = None


class CategoryCResult(BaseModel):
    """Fires when budget and/or preferred study country is missing --
    either signal alone makes a single-shot hard filter meaningless, so
    Stage 2 should try all three tuition brackets instead of one."""

    applies: bool
    missing_budget: bool
    missing_country: bool
    budget_brackets: list[Literal["high", "moderate", "low_no_tuition"]] = Field(
        default_factory=list
    )


class CategoryDResult(BaseModel):
    """Fires when the student has a visa rejection on record -- a negative
    filter, independent of whether anything else is missing."""

    applies: bool
    negative_filter_countries: list[str] = Field(default_factory=list)


class CategoryMatrixResult(BaseModel):
    category_a: CategoryAResult
    category_b: CategoryBResult
    category_c: CategoryCResult
    category_d: CategoryDResult
    assigned_categories: list[CategoryLetter]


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
        budget_brackets=["high", "moderate", "low_no_tuition"] if applies else [],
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


class WidgetSubmissionResponse(BaseModel):
    status: Literal["incomplete", "classified"]
    problems: list[str] = Field(default_factory=list)  # only set when status == "incomplete"
    assigned_categories: list[CategoryLetter] = Field(default_factory=list)
    category_a: CategoryAResult | None = None
    category_b: CategoryBResult | None = None
    category_c: CategoryCResult | None = None
    category_d: CategoryDResult | None = None


def classify_profile(profile: StudentProfilePayload) -> WidgetSubmissionResponse:
    """The full Stage 1 pipeline: threshold check, then (only if it
    passes) the category matrix. Pure function, no I/O -- Stage 2's
    search and Sprint 9's Mongo session logging are separate concerns."""
    threshold = check_minimum_threshold(profile)
    if not threshold.passed:
        return WidgetSubmissionResponse(status="incomplete", problems=threshold.problems)
    matrix = evaluate_category_matrix(profile)
    return WidgetSubmissionResponse(
        status="classified",
        assigned_categories=matrix.assigned_categories,
        category_a=matrix.category_a,
        category_b=matrix.category_b,
        category_c=matrix.category_c,
        category_d=matrix.category_d,
    )
