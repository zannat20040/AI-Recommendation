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

import unicodedata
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
    evaluate_category_matrix below).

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
    check_minimum_threshold() below, alongside the existing blank/cgpa-
    range checks it already does.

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
    # for the matching engine's reasoning call (matching_reasoning.py).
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


def _contains_letter(value: str) -> bool:
    # str.isalpha() is Unicode-aware per character -- this correctly accepts
    # any script (Bengali, Arabic, Chinese, ...), not just A-Z, since nothing
    # here should assume English-alphabet-only input.
    return any(ch.isalpha() for ch in value)


def _check_free_text(
    problems: list[str], field_name: str, value: str | None, *, require_letter: bool
) -> None:
    """Shared rule for every free-text field: None means "not provided" and
    is always fine (these are optional except the three required fields,
    which are checked separately above); a PROVIDED value must be non-blank
    after stripping, and -- except for intake_preference, where a bare year
    like "2026" is a legitimate if incomplete answer -- must contain at
    least one letter, catching garbage/nonsense Pydantic's type system
    alone can't (a whitespace-only or all-digit string is still a valid
    non-None `str`)."""
    if value is None:
        return
    if not value.strip():
        problems.append(f"{field_name} is blank")
    elif require_letter and not _contains_letter(value):
        problems.append(f"{field_name} must contain at least one letter")


_VOWELS = frozenset("aeiou")


def _base_letters_lower(text: str) -> str:
    """NFD-decomposes accented characters (e.g. 'é' -> 'e' + a combining
    acute mark) and strips the combining marks, so an accented real name
    still has its vowels recognized as vowels by _looks_like_gibberish
    below -- this must not misfire on real names just because they carry
    a diacritic."""
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _looks_like_gibberish(token: str) -> bool:
    """Real-language sanity check (roadmap.md §9.17), deliberately narrow:
    a real word or name of 4+ letters with ZERO vowels, or ZERO
    consonants, is vanishingly rare in any Latin-script language -- this
    reliably catches keyboard-mash like "bdsfh" (zero vowels) or an
    all-vowel string (zero consonants), with near-zero false-positive
    risk on real short words/acronyms (which this check exempts by
    requiring 4+ letters). Does NOT catch subtler scrambles that mix
    vowels and consonants but still aren't real words (e.g. "DFASDFA",
    "DASG", "hdghseee") -- a real, known, accepted gap for this pass, not
    an oversight; see §9.17 for why a stricter rule risks flagging real
    words (a real English word can have a 5-consonant run, e.g.
    "strengths"). §9.17 also covers the complementary LLM-based check
    (matching_reasoning.py's data_quality_note) added specifically to
    catch what this regex can't.

    Latin-script only, by design: the a/e/i/o/u vowel concept this check
    is built on has no meaning for a non-Latin script (Bengali, Arabic,
    Chinese, ...) -- applying it there would misfire on every real
    non-Latin word, a real risk for this system's actual student
    population (confirmed real, existing test: previous_major accepts
    Bengali script). Any token containing a non-Latin letter (after NFD
    strips diacritics, so an accented Latin name like "José" still
    qualifies as Latin-script) is exempted entirely, same "don't guess
    when a check doesn't meaningfully apply" discipline this codebase
    already uses for ambiguous-scale CGPA comparisons."""
    letters = [ch for ch in _base_letters_lower(token) if ch.isalpha()]
    if len(letters) < 4:
        return False
    if not all("a" <= ch <= "z" for ch in letters):
        return False
    has_vowel = any(ch in _VOWELS for ch in letters)
    has_consonant = any(ch not in _VOWELS for ch in letters)
    return not (has_vowel and has_consonant)


def _check_not_gibberish(problems: list[str], field_name: str, value: str | None) -> None:
    """Applied only to fields prone to random/careless typing where a
    plausible real value is expected (name, previous_major, desired_course
    -- see check_minimum_threshold below) -- NOT every free-text field.
    Checked per whitespace-separated token, so a single garbled word inside
    an otherwise-real multi-word value (e.g. "Computer Scxyz") is still
    caught. Reports only the first gibberish token found -- one clear
    problem message is enough for the student to act on."""
    if value is None:
        return
    for token in value.split():
        if _looks_like_gibberish(token):
            problems.append(
                f'{field_name} contains "{token}", which doesn\'t look like a real word -- '
                "please check and re-enter"
            )
            return


def check_minimum_threshold(profile: StudentProfilePayload) -> ThresholdCheckResult:
    """Sanity-checks the core academic fields in ways Pydantic's type
    system alone can't: a whitespace-only string is still a valid `str`,
    and a cgpa of 9 is still a valid `float` even against a 4.0 scale.
    cgpa and grade_descriptor are each optional, but not BOTH -- a
    qualitative-only grading system (UK Honours classes, Masters
    Distinction/Merit/Pass) satisfies the grade requirement just as well
    as a numeric one; only their joint absence is a problem. Runs BEFORE
    the category matrix -- an incomplete or nonsensical core profile
    never reaches classification."""
    problems: list[str] = []
    _check_free_text(problems, "name", profile.name, require_letter=True)
    _check_not_gibberish(problems, "name", profile.name)
    _check_free_text(problems, "previous_major", profile.previous_major, require_letter=True)
    _check_not_gibberish(problems, "previous_major", profile.previous_major)
    _check_free_text(
        problems, "previous_degree_level", profile.previous_degree_level, require_letter=True
    )
    _check_free_text(
        problems, "desired_degree_level", profile.desired_degree_level, require_letter=True
    )
    if profile.cgpa is None:
        if not profile.grade_descriptor:
            problems.append("either a CGPA/GPA or a grade descriptor is required")
    elif not (0 <= profile.cgpa <= profile.cgpa_scale):
        problems.append(f"cgpa {profile.cgpa} is out of range for a {profile.cgpa_scale} scale")
    _check_free_text(problems, "grade_descriptor", profile.grade_descriptor, require_letter=True)
    _check_free_text(problems, "desired_course", profile.desired_course, require_letter=True)
    _check_not_gibberish(problems, "desired_course", profile.desired_course)
    _check_free_text(problems, "intake_preference", profile.intake_preference, require_letter=False)
    _check_free_text(problems, "nationality", profile.nationality, require_letter=True)
    _check_free_text(
        problems,
        "current_residence_country",
        profile.current_residence_country,
        require_letter=True,
    )
    if profile.work_experience is not None:
        _check_free_text(
            problems, "work_experience.field", profile.work_experience.field, require_letter=True
        )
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
