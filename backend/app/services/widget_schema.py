"""Pydantic schema for the widget's chat-style intake and its Stage 1
classification results.

Pure data models -- the minimum-threshold check logic lives in
widget_threshold.py, the 4-category matrix logic in widget_matrix.py; both
import their input/output models from here rather than from widget.py
directly.
"""

from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.services.alumni_extraction import EnglishTestSchema

CgpaScale = Literal[4.0, 5.0, 10.0, 100.0]  # shared with student_submissions.py


def validate_phone_format(value: str) -> str:
    """Shared with app/services/student_submissions.py's own contact model
    -- deliberately permissive on formatting (spaces/dashes/parens/+ all
    allowed) rather than pulling in a full international-dialing-plan
    library, since nothing in this codebase does telephony, just collects
    a plausible contact number."""
    if any(ch.isalpha() for ch in value):
        raise ValueError("phone must not contain letters")
    if sum(ch.isdigit() for ch in value) < 7:
        raise ValueError("phone must contain at least 7 digits")
    return value


class WorkExperienceSchema(BaseModel):
    years: float = Field(ge=0)
    field: str | None = Field(default=None, max_length=100)
    publications_count: int = Field(default=0, ge=0)


class StudentProfilePayload(BaseModel):
    """The widget's chat-style intake, submitted once at the end of the
    question sequence. Core academic fields are required; everything else
    is an optional preference/circumstance field -- Categories B/C/D exist
    specifically to handle those when missing, not to reject on them (see
    evaluate_category_matrix in widget_matrix.py).

    Free-text max_length values mirror existing precedent elsewhere in
    this codebase rather than inventing new numbers: 255 matches
    alumni_previous_major/enrolled_course, 100 matches
    alumni_previous_degree_level (deliberately widened from 50 earlier in
    this project specifically because degree-level free text like
    "Postgraduate Certificate" didn't fit), 50 matches the outcome step's
    intake column. Content sanity beyond length (blank-after-strip, "must
    contain a letter") is NOT expressed here -- Pydantic can enforce
    length but not "at least one Unicode letter" without a regex library
    this project doesn't otherwise depend on, so that lives in
    check_minimum_threshold() in widget_threshold.py, alongside the
    existing blank/cgpa-range checks it already does.

    name/email/phone are required contact info -- collected so results
    can actually be delivered (roadmap.md Sprint 9: PDF report + SendGrid
    dispatch), not because they matter to Stage 1 classification at all;
    no category evaluator ever reads them. Unlike the alumni pipeline,
    which deterministically STRIPS names/emails/phones before anything is
    stored (app/services/pii.py), this is the live student deliberately
    giving their own contact info so the system can reach them back --
    the opposite privacy shape, not an oversight. Nothing here persists
    it yet (classify_profile() is pure, no DB/Mongo write) -- whoever
    builds Sprint 9's session logging should be aware this PII would then
    land in Mongo verbatim, unlike alumni records."""

    name: str = Field(max_length=255)
    email: EmailStr
    phone: str = Field(max_length=30)

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, value: str) -> str:
        return validate_phone_format(value)

    # required core academic fields
    previous_major: str = Field(max_length=255)
    previous_degree_level: str = Field(max_length=100)  # free text (Diploma/BSc/MSc/...),
    # not a closed enum -- matches alumni_previous_degree_level's convention elsewhere
    cgpa: float | None = None
    cgpa_scale: CgpaScale = 4.0
    # a QUALITATIVE grade/class for the SAME degree cgpa describes (e.g. "First
    # Class Honours", "Distinction") -- many grading systems (UK Honours
    # classes, Masters Distinction/Merit/Pass) have no numeric CGPA at all.
    # check_minimum_threshold() below treats "cgpa present OR grade_descriptor
    # present" as satisfying the grade requirement; both can also be given
    # together (mirrors alumni_grade_descriptor's own independence from
    # alumni_cgpa in the extraction pipeline).
    grade_descriptor: str | None = Field(default=None, max_length=255)
    desired_degree_level: str = Field(max_length=100)

    # optional preference / circumstance fields
    desired_course: str | None = Field(default=None, max_length=255)
    preferred_countries: list[str] = Field(default_factory=list)
    budget_annual_gbp: float | None = Field(default=None, ge=0)
    intake_preference: str | None = Field(default=None, max_length=50)
    english_test: EnglishTestSchema | None = None
    previous_education_fully_english: bool = False  # self-declared waiver signal;
    # only consulted by Category B when english_test is None -- never overrides
    # a real score
    moi_accepted: bool = False  # self-declared: has an accepted Medium of
    # Instruction letter; only consulted when english_test is None AND
    # previous_education_fully_english is False
    visa_rejection_history: list[str] = Field(default_factory=list)  # rejecting countries
    work_experience: WorkExperienceSchema | None = None
    # Country of origin/passport nationality, and where the applicant
    # currently lives -- distinct concepts, mirrors alumni_nationality/
    # alumni_current_residence_country's VARCHAR(100) exactly (roadmap.md
    # 9.8: added here 2026-07-28, un-deferring widget collection; whether
    # Sprint 7's hard filter weighs them is a separate, still-open question
    # this does not decide). Country-name validity is enforced client-side
    # only, same as preferred_countries/visa_rejection_history -- not
    # re-validated here.
    nationality: str | None = Field(default=None, max_length=100)
    current_residence_country: str | None = Field(default=None, max_length=100)
    # Whether the student would need a scholarship to fund their studies --
    # a live student's stated NEED, distinct from (and unrelated to)
    # alumni_got_scholarship, which records an alumni's real OUTCOME
    # (whether one was actually awarded) after the fact. Nullable, not a
    # plain bool like moi_accepted/previous_education_fully_english: those
    # two are always explicitly answered by the chat flow itself, while
    # this field can also arrive via the document-upload review form (never
    # extracted from a document -- see student_submissions.py), so None is
    # a real, distinct "not stated" state, not just an unset default. Never
    # read by classify_profile()/check_minimum_threshold() -- context-only
    # for the matching engine's reasoning call (matching_ranking.py).
    scholarship_required: bool | None = None
    # Admin lead-visibility Phase 1 (2026-07-31): correlates a real
    # /matching/search call back to the same real student_submissions row
    # Stage 1 (classify_profile's caller, /widget/submit-profile) already
    # persisted -- populated by the WIDGET from WidgetSubmissionResponse's
    # own submission_id, never sent by a student directly, never read by
    # classify_profile()/check_minimum_threshold()/evaluate_category_matrix
    # (purely a persistence-correlation detail, zero effect on
    # classification). None for a request that never went through Stage 1
    # first (defensive; every real widget call does).
    submission_id: str | None = None
    # Admin lead-triage signal (2026-08-01): "Would you like a counsellor to
    # reach out to you directly?", asked as the LAST, mandatory question in
    # both flows -- distinct from student_submission_contacts.
    # consent_to_contact (the upload flow's separate, optional contact-
    # screen opt-in). Drives the admin /leads page's priority column only;
    # never read by classify_profile()/check_minimum_threshold()/
    # evaluate_category_matrix.
    priority: Literal["high", "low"]


class ThresholdCheckResult(BaseModel):
    passed: bool
    problems: list[str] = Field(default_factory=list)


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
    either signal alone makes a single-shot hard filter meaningless.
    Echoes back whichever of the two WAS actually provided (mirroring
    CategoryDResult's pattern of carrying real data, not just booleans) so
    a consumer never has to separately track the raw submission to know
    what's already known. budget_brackets keys specifically on
    missing_budget, not on applies -- a known budget doesn't need a
    3-bracket search regardless of whether country is also missing; Stage
    2 would search the single bracket the known budget actually falls
    into."""

    applies: bool
    missing_budget: bool
    missing_country: bool
    provided_budget_annual_gbp: float | None = None  # the actual value when missing_budget is False
    provided_countries: list[str] = Field(
        default_factory=list
    )  # the actual list when missing_country is False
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


class WidgetSubmissionResponse(BaseModel):
    status: Literal["incomplete", "classified"]
    problems: list[str] = Field(default_factory=list)  # only set when status == "incomplete"
    assigned_categories: list[CategoryLetter] = Field(default_factory=list)
    category_a: CategoryAResult | None = None
    category_b: CategoryBResult | None = None
    category_c: CategoryCResult | None = None
    category_d: CategoryDResult | None = None
    # Admin lead-visibility Phase 1 (2026-07-31): the real submission_id
    # the route (NOT classify_profile itself, which stays a pure function
    # with zero new params) generated for this call and fired a
    # background-task persistence write for. The widget threads this back
    # onto StudentProfilePayload.submission_id before its own
    # /matching/search call, so that AI response can be linked to the same
    # real row. None whenever the persistence write itself couldn't even
    # be scheduled -- never blocks or changes `status`/the category result
    # above either way.
    submission_id: str | None = None
