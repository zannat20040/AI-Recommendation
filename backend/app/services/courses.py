"""Intake-based course catalog (docs/adr-intake-based-courses.md).

course          stable identity: (university, normalized name, degree, campus, study mode)
course_intake   the unit of data AND of refresh: (course, month, year)

Deliberately a SEPARATE module from course_entries.py (the legacy one-blob-
per-course model): both coexist until the legacy flow is retired in the
last phase, and nothing here imports the legacy models.

Intake data is narrative-first (ADR decision 2): matching keeps using the
UNIVERSITY-level minimums, so course/intake data only feeds display, the
rendered PDF and RAG. Consolidated paragraphs (one english_requirement, one
fees paragraph) therefore beat many typed columns. A value the source does
not state is None -- never invented.

Status is `active | inactive` -- deliberately NOT the chunk vocabulary
(staging | scraped | flagged). A hard delete of an intake/course is a
separate, Pinecone-first operation (app/services/intake_push.py); nothing
in this module deletes a row.
"""

import json
import re
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, computed_field, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import universities

IntakeStatus = Literal["active", "inactive"]
_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


# ── identity ──────────────────────────────────────────────────────────


def normalize_text(value: str) -> str:
    """Lowercase, '&' -> 'and', punctuation-insensitive, whitespace-collapsed
    -- so 'MSc Accounting & Finance' and 'MSc  Accounting and Finance' are
    one course. Single definition: never reimplemented per caller."""
    value = value.strip().lower().replace("&", " and ")
    value = re.sub(r"[^\w\s]", " ", value)
    return " ".join(value.split())


_norm = normalize_text


# A course must never be created twice, however the AI words it this time. The
# stored key is therefore built from CANONICAL parts only:
#   name        lower-case, "(Hons)" dropped, "1-Year Top-Up" == "Top-Up"
#   degree      collapsed to a class (undergraduate / postgraduate / professional)
#   study mode  collapsed to full time / part time / blended / online
# Campus is free text and cannot be canonicalised, so it is NOT in the base key:
# two campus strings are the same place when they share most of their words
# (_campus_compatible); only clearly different campuses get their own course.

_YEARS_BEFORE_VARIANT_RE = re.compile(
    r"\b(?:\d+|one|two|three|four)\s*year\s+(?=top\s*up|accelerated)"
)
_UNDERGRAD_WORDS = frozenset(
    "undergraduate ba bsc beng llb bed bachelor bachelors hnd hnc foundation".split()
)
_POSTGRAD_WORDS = frozenset(
    "postgraduate masters master msc ma mba llm meng mres mphil phd pgce pgdip".split()
)
_PROFESSIONAL_WORDS = frozenset("professional acca cima cmi cilex qualification".split())
_CAMPUS_STOPWORDS = frozenset("in at the campus of and".split())


def canonical_course_name(name: str) -> str:
    text_ = _norm(name)
    text_ = re.sub(r"\bhons\b", " ", text_)
    text_ = _YEARS_BEFORE_VARIANT_RE.sub("", text_)
    return " ".join(text_.split())


def canonical_degree_class(degree: str) -> str:
    words = set(_norm(degree).split())
    if words & _POSTGRAD_WORDS:
        return "postgraduate"
    if words & _UNDERGRAD_WORDS:
        return "undergraduate"
    if words & _PROFESSIONAL_WORDS:
        return "professional"
    return _norm(degree)


def canonical_study_mode(mode: str) -> str:
    text_ = _norm(mode)
    found = [
        label
        for label, needle in (
            ("full time", "full time"),
            ("part time", "part time"),
            ("blended", "blended"),
            ("online", "online"),
            ("distance", "distance"),
        )
        if needle in text_
    ]
    return "+".join(found) if found else text_


def campus_tokens(campus: str) -> frozenset[str]:
    return frozenset(w for w in _norm(campus).split() if w not in _CAMPUS_STOPWORDS)


def campus_compatible(a: str, b: str) -> bool:
    """Same place? An unstated campus fits any; otherwise more than half of the
    smaller word set must be shared ("London" fits "7 Bedford Square, central
    London"; "Birmingham" does not)."""
    ta, tb = campus_tokens(a), campus_tokens(b)
    if not ta or not tb:
        return True
    return len(ta & tb) / min(len(ta), len(tb)) > 0.5


def build_identity_key(course_name: str, degree_level: str, campus: str, study_mode: str) -> str:
    """Base key (campus deliberately ignored, see above)."""
    return "|".join(
        (
            canonical_course_name(course_name),
            canonical_degree_class(degree_level),
            canonical_study_mode(study_mode),
        )
    )


def month_label(month: int, year: int) -> str:
    return f"{_MONTH_NAMES[month - 1]} {year}"


INTAKE_TERMS = ("fall", "winter", "spring", "summer")
# The month a term stands for only where the fee's academic year is worked out
# (Aug-Dec starts that year's "YYYY/YY", Jan-Jul the previous year's). Never shown.
_TERM_REFERENCE_MONTH = {"fall": 9, "winter": 1, "spring": 1, "summer": 6}


def term_reference_month(term: str) -> int:
    return _TERM_REFERENCE_MONTH[term]


_TERM_START_MONTH = {"fall": 9, "winter": 1, "spring": 3, "summer": 6}
_ACADEMIC_YEAR = re.compile(r"\b(20\d\d)\s*[-\u2013/]\s*(?:20)?(\d\d)\b")


def period_is_past(
    month: int | None, term: str | None, year: int, today: date | None = None
) -> bool:
    """True once the intake has already started (a month still running counts as current).
    Only current and upcoming intakes are wanted."""
    today = today or date.today()
    start = month if month is not None else _TERM_START_MONTH.get(term or "", 1)
    return (year, start) < (today.year, today.month)


def only_past_academic_years(text: str, today: date | None = None) -> bool:
    """True if the text names academic years (2025-2026, 2025/26) and EVERY one of them
    started before the current academic year (which begins in August)."""
    today = today or date.today()
    current_start = today.year if today.month >= 8 else today.year - 1
    starts = [int(m.group(1)) for m in _ACADEMIC_YEAR.finditer(text)]
    return bool(starts) and all(start < current_start for start in starts)


def intake_label(month: int | None, term: str | None, year: int) -> str:
    """ "October 2027" for a month intake, "Fall 2027" for a term intake."""
    if month is not None:
        return month_label(month, year)
    return f"{(term or '').capitalize()} {year}"


# ── models ────────────────────────────────────────────────────────────


class IntakeScholarship(BaseModel):
    name: str = Field(max_length=255)
    amount: str | None = Field(default=None, max_length=255)
    eligibility: str | None = Field(default=None, max_length=2000)
    deadline: date | None = None


class IntakeData(BaseModel):
    """Everything that can differ per intake. All optional: a freshly
    created intake is simply empty, and 'the page did not say' stays None."""

    academic_requirement: str | None = Field(default=None, max_length=4000)
    # ONE paragraph covering every accepted test, component minimums, MOI
    # and exemptions -- not a (type, score, notes) triple.
    english_requirement: str | None = Field(default=None, max_length=4000)
    country_specific_requirement: str | None = Field(default=None, max_length=4000)
    required_documents: list[str] = Field(default_factory=list)
    additional_requirements: str | None = Field(default=None, max_length=4000)
    # ONE paragraph with ALL money information: tuition (per-year/total,
    # home vs international), deposit, other charges.
    fees: str | None = Field(default=None, max_length=4000)
    scholarships: list[IntakeScholarship] = Field(default_factory=list)
    # explicit "reviewed, genuinely none" -- an empty list alone means "not entered yet"
    no_scholarship: bool = False
    university_accommodation: str | None = Field(default=None, max_length=4000)
    private_accommodation: str | None = Field(default=None, max_length=4000)
    # ONE paragraph with every date the page gives (application, scholarship,
    # deposit and CAS deadlines, induction, start, latest arrival).
    key_dates: str | None = Field(default=None, max_length=4000)


# fields that count toward an intake's fill percentage (every IntakeData field)
_COUNTED_FIELDS: tuple[str, ...] = (
    "academic_requirement",
    "english_requirement",
    "country_specific_requirement",
    "required_documents",
    "additional_requirements",
    "fees",
    "scholarships",  # also satisfied by no_scholarship
    "university_accommodation",
    "private_accommodation",
    "key_dates",
)


def compute_intake_fill_percentage(data: IntakeData) -> int:
    filled = 0
    for name in _COUNTED_FIELDS:
        value = getattr(data, name)
        if name == "scholarships":
            filled += 1 if (value or data.no_scholarship) else 0
        elif isinstance(value, str):
            filled += 1 if value.strip() else 0
        elif isinstance(value, list):
            filled += 1 if value else 0
        else:
            filled += 1 if value is not None else 0
    return round(100 * filled / len(_COUNTED_FIELDS))


class CourseCreate(BaseModel):
    course_name: str = Field(min_length=1, max_length=255)
    degree_level: str = Field(min_length=1, max_length=100)
    campus: str = Field(default="", max_length=255)
    study_mode: str = Field(default="", max_length=100)
    duration: str = Field(default="", max_length=255)


class CourseUpdate(CourseCreate):
    pass


class Course(BaseModel):
    id: int
    master_university_id: str
    course_name: str
    degree_level: str
    campus: str
    study_mode: str
    duration: str
    ai_created: bool
    needs_review: bool
    created_at: datetime
    updated_at: datetime


class CourseSummary(Course):
    """List row: counts only -- never the (large) per-intake JSONB, so a
    university with hundreds of courses stays a cheap page to load."""

    intake_count: int
    active_intake_count: int


class CoursePage(BaseModel):
    items: list[CourseSummary]
    total: int


class IntakeCreate(BaseModel):
    """A month intake or a term intake (fall/winter/spring/summer): exactly one."""

    intake_month: int | None = Field(default=None, ge=1, le=12)
    intake_term: Literal["fall", "winter", "spring", "summer"] | None = None
    intake_year: int = Field(ge=2000, le=2100)
    data: IntakeData = Field(default_factory=IntakeData)

    @model_validator(mode="after")
    def _month_or_term(self) -> "IntakeCreate":
        if (self.intake_month is None) == (self.intake_term is None):
            raise ValueError("give either a month or a term, not both and not neither")
        return self


class Intake(BaseModel):
    id: int
    course_id: int
    intake_month: int | None
    intake_term: str | None = None
    intake_year: int
    status: IntakeStatus
    inactive_reason: str | None
    inactive_at: datetime | None
    data: IntakeData
    field_provenance: dict[str, Any]
    pushed_pdf_source_id: str | None
    pushed_at: datetime | None
    last_refreshed_at: datetime | None
    last_refresh_state: str | None
    last_refresh_error: str | None
    created_at: datetime
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def label(self) -> str:
        return intake_label(self.intake_month, self.intake_term, self.intake_year)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def fill_percent(self) -> int:
        return compute_intake_fill_percentage(self.data)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def needs_push(self) -> bool:
        """Data changed since it was last pushed to the scrape pipeline (or
        never pushed) -- a live comparison of two real timestamps, never a
        stored flag that could drift."""
        return self.pushed_at is None or self.updated_at > self.pushed_at


class IntakeStatusChange(BaseModel):
    status: IntakeStatus
    reason: str | None = Field(default=None, max_length=500)


class IntakeHistoryEntry(BaseModel):
    id: int
    intake_id: int
    changed_at: datetime
    source: str
    actor: str | None
    diff: dict[str, Any]


# ── errors ────────────────────────────────────────────────────────────


class CourseNotFoundError(Exception):
    def __init__(self, course_id: int) -> None:
        super().__init__(f"course {course_id!r} does not exist for this university")
        self.course_id = course_id


class IntakeNotFoundError(Exception):
    def __init__(self, intake_id: int) -> None:
        super().__init__(f"intake {intake_id!r} does not exist")
        self.intake_id = intake_id


class CourseAlreadyExistsError(Exception):
    def __init__(self, existing_id: int) -> None:
        super().__init__(f"a course with the same identity already exists (id {existing_id})")
        self.existing_id = existing_id


class IntakeAlreadyExistsError(Exception):
    def __init__(self, existing_id: int) -> None:
        super().__init__(f"this course already has that intake (id {existing_id})")
        self.existing_id = existing_id


class ReactivationNeedsFreshDataError(Exception):
    """Stale-data protection (same spirit as the source-level Restore rule):
    an inactive intake may only go active again once its data has been
    refreshed or edited AFTER it was deactivated."""

    def __init__(self) -> None:
        super().__init__(
            "this intake's data has not been refreshed or edited since it was deactivated; "
            "refresh it (or update its data) before reactivating"
        )


# ── SQL ───────────────────────────────────────────────────────────────

_COURSE_COLUMNS = """
    id, master_university_id, course_name, degree_level, campus, study_mode, duration,
    ai_created, needs_review, created_at, updated_at
    """

_INTAKE_COLUMNS = """
    id, course_id, intake_month, intake_term, intake_year, status, inactive_reason,
    inactive_at, data, field_provenance, pushed_pdf_source_id, pushed_at, last_refreshed_at,
    last_refresh_state, last_refresh_error, created_at, updated_at
    """

_INSERT_COURSE = text(f"""
    INSERT INTO course
        (master_university_id, course_name, degree_level, campus, study_mode, duration,
         identity_key, ai_created, needs_review)
    VALUES
        (:master_university_id, :course_name, :degree_level, :campus, :study_mode, :duration,
         :identity_key, :ai_created, :needs_review)
    ON CONFLICT (master_university_id, identity_key) DO NOTHING
    RETURNING {_COURSE_COLUMNS}
    """)

_SELECT_COURSES_BY_BASE_KEY = text(f"""
    SELECT {_COURSE_COLUMNS}, identity_key FROM course
    WHERE master_university_id = :master_university_id
      AND (identity_key = :base_key OR identity_key LIKE :base_key || '|%')
    ORDER BY id
    """)

_SELECT_ONE_COURSE = text(f"""
    SELECT {_COURSE_COLUMNS} FROM course
    WHERE id = :id AND master_university_id = :master_university_id
    """)

_UPDATE_COURSE = text(f"""
    UPDATE course SET course_name = :course_name, degree_level = :degree_level,
        campus = :campus, study_mode = :study_mode, duration = :duration,
        identity_key = :identity_key, needs_review = FALSE, updated_at = CURRENT_TIMESTAMP
    WHERE id = :id AND master_university_id = :master_university_id
    RETURNING {_COURSE_COLUMNS}
    """)

_COUNT_COURSES = text("""
    SELECT COUNT(*) FROM course
    WHERE master_university_id = :master_university_id
      AND (:q = '' OR identity_key LIKE '%' || :q || '%')
    """)

_LIST_COURSES = text("""
    SELECT c.id, c.master_university_id, c.course_name, c.degree_level, c.campus, c.study_mode,
           c.duration, c.ai_created, c.needs_review, c.created_at, c.updated_at,
           COUNT(ci.id) AS intake_count,
           COUNT(ci.id) FILTER (WHERE ci.status = 'active') AS active_intake_count
    FROM course c LEFT JOIN course_intake ci ON ci.course_id = c.id
    WHERE c.master_university_id = :master_university_id
      AND (:q = '' OR c.identity_key LIKE '%' || :q || '%')
    GROUP BY c.id
    ORDER BY c.course_name, c.id
    LIMIT :limit OFFSET :offset
    """)

_INSERT_INTAKE = text(f"""
    INSERT INTO course_intake (course_id, intake_month, intake_term, intake_year, data)
    VALUES (:course_id, CAST(:intake_month AS SMALLINT), CAST(:intake_term AS VARCHAR),
            :intake_year, CAST(:data AS JSONB))
    ON CONFLICT DO NOTHING
    RETURNING {_INTAKE_COLUMNS}
    """)

_SELECT_INTAKE_ID = text("""
    SELECT id FROM course_intake
    WHERE course_id = :course_id
      AND intake_month IS NOT DISTINCT FROM CAST(:intake_month AS SMALLINT)
      AND intake_term IS NOT DISTINCT FROM CAST(:intake_term AS VARCHAR)
      AND intake_year = :intake_year
    """)

_SELECT_INTAKES = text(f"""
    SELECT {_INTAKE_COLUMNS} FROM course_intake WHERE course_id = :course_id
    ORDER BY intake_year, intake_month NULLS LAST, intake_term
    """)

_SELECT_ONE_INTAKE = text(f"""
    SELECT {_INTAKE_COLUMNS} FROM course_intake WHERE id = :id
    """)

_SELECT_ONE_INTAKE_FOR_UPDATE = text(f"""
    SELECT {_INTAKE_COLUMNS} FROM course_intake WHERE id = :id FOR UPDATE
    """)

_UPDATE_INTAKE_DATA = text(f"""
    UPDATE course_intake
    SET data = CAST(:data AS JSONB), field_provenance = CAST(:provenance AS JSONB),
        updated_at = CURRENT_TIMESTAMP
    WHERE id = :id
    RETURNING {_INTAKE_COLUMNS}
    """)

_UPDATE_INTAKE_STATUS = text(f"""
    UPDATE course_intake
    SET status = :status, inactive_reason = :reason,
        inactive_at = CASE WHEN CAST(:status AS VARCHAR) = 'inactive'
                      THEN CURRENT_TIMESTAMP ELSE NULL END,
        updated_at = CURRENT_TIMESTAMP
    WHERE id = :id
    RETURNING {_INTAKE_COLUMNS}
    """)

_SET_INTAKE_PUSHED = text(f"""
    UPDATE course_intake
    SET pushed_pdf_source_id = :pdf_id, pushed_at = CURRENT_TIMESTAMP
    WHERE id = :id
    RETURNING {_INTAKE_COLUMNS}
    """)

_SELECT_INTAKE_BY_MONTH = text(f"""
    SELECT {_INTAKE_COLUMNS} FROM course_intake
    WHERE course_id = :course_id
      AND intake_month IS NOT DISTINCT FROM CAST(:intake_month AS SMALLINT)
      AND intake_term IS NOT DISTINCT FROM CAST(:intake_term AS VARCHAR)
      AND intake_year = :intake_year
    """)

_MARK_REFRESH_RESULT = text("""
    UPDATE course_intake
    SET last_refresh_state = CAST(:state AS VARCHAR), last_refresh_error = :error,
        last_refreshed_at = CASE WHEN CAST(:state AS VARCHAR) = 'ok' THEN CURRENT_TIMESTAMP
                                 ELSE last_refreshed_at END
    WHERE id = :id
    """)

_UPSERT_COURSE_SOURCE = text("""
    INSERT INTO course_source
        (course_id, intake_id, url, normalized_url, role, state, content_hash, last_fetch_error)
    VALUES
        (:course_id, :intake_id, :url, :normalized_url, :role, :state, :content_hash, :error)
    ON CONFLICT (course_id, normalized_url) DO UPDATE SET
        role = EXCLUDED.role, state = EXCLUDED.state, content_hash = EXCLUDED.content_hash,
        last_fetch_error = EXCLUDED.last_fetch_error, last_seen_at = CURRENT_TIMESTAMP
    """)

_LAST_HISTORY_AT = text("""
    SELECT MAX(changed_at) FROM course_intake_history WHERE intake_id = :intake_id
    """)

_INSERT_HISTORY = text("""
    INSERT INTO course_intake_history (intake_id, source, actor, diff)
    VALUES (:intake_id, :source, :actor, CAST(:diff AS JSONB))
    """)

_SELECT_HISTORY = text("""
    SELECT id, intake_id, changed_at, source, actor, diff FROM course_intake_history
    WHERE intake_id = :intake_id ORDER BY changed_at DESC, id DESC LIMIT :limit
    """)

_SELECT_UNIVERSITY_OF_INTAKE = text("""
    SELECT c.master_university_id FROM course_intake ci JOIN course c ON c.id = ci.course_id
    WHERE ci.id = :id
    """)


# ── row mapping ───────────────────────────────────────────────────────


def _json(raw: Any) -> Any:
    return json.loads(raw) if isinstance(raw, str) else raw


def _row_to_course(row: Any) -> Course:
    return Course(**{k: getattr(row, k) for k in Course.model_fields})


def _row_to_intake(row: Any) -> Intake:
    values = {k: getattr(row, k) for k in Intake.model_fields if k not in ("data",)}
    values["data"] = IntakeData.model_validate(_json(row.data) or {})
    values["field_provenance"] = _json(row.field_provenance) or {}
    return Intake(**values)


def compute_data_diff(old: IntakeData, new: IntakeData) -> dict[str, dict[str, Any]]:
    """{field: {"old": ..., "new": ...}} for CHANGED fields only (JSON-safe)."""
    old_d, new_d = old.model_dump(mode="json"), new.model_dump(mode="json")
    return {k: {"old": old_d[k], "new": new_d[k]} for k in new_d if old_d[k] != new_d[k]}


# ── courses ───────────────────────────────────────────────────────────


async def create_course(
    engine: AsyncEngine,
    master_university_id: str,
    payload: CourseCreate,
    *,
    ai_created: bool = False,
) -> Course:
    """Raises UniversityNotFoundError / CourseAlreadyExistsError. An
    AI-created course is flagged needs_review so an admin can see it came
    from extraction, not manual entry (ADR decision 4: no approve step --
    nothing reaches students before the manual cutover anyway)."""
    if not await universities.university_exists(engine, master_university_id):
        raise universities.UniversityNotFoundError(master_university_id)
    existing, key = await resolve_identity(
        engine,
        master_university_id,
        payload.course_name,
        payload.degree_level,
        payload.campus,
        payload.study_mode,
    )
    if existing is not None:
        raise CourseAlreadyExistsError(existing.id)
    params = {
        "master_university_id": master_university_id,
        **payload.model_dump(),
        "identity_key": key,
        "ai_created": ai_created,
        "needs_review": ai_created,
    }
    async with engine.begin() as conn:
        row = (await conn.execute(_INSERT_COURSE, params)).first()
    if row is None:
        # lost a race with another writer on the same key
        raced, _ = await resolve_identity(
            engine,
            master_university_id,
            payload.course_name,
            payload.degree_level,
            payload.campus,
            payload.study_mode,
        )
        raise CourseAlreadyExistsError(raced.id if raced else 0)
    return _row_to_course(row)


async def get_course(engine: AsyncEngine, master_university_id: str, course_id: int) -> Course:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                _SELECT_ONE_COURSE, {"id": course_id, "master_university_id": master_university_id}
            )
        ).first()
    if row is None:
        raise CourseNotFoundError(course_id)
    return _row_to_course(row)


async def list_courses(
    engine: AsyncEngine,
    master_university_id: str,
    *,
    q: str = "",
    limit: int = 50,
    offset: int = 0,
) -> CoursePage:
    params = {
        "master_university_id": master_university_id,
        "q": _norm(q),
        "limit": limit,
        "offset": offset,
    }
    async with engine.connect() as conn:
        total = (await conn.execute(_COUNT_COURSES, params)).scalar_one()
        rows = (await conn.execute(_LIST_COURSES, params)).all()
    items = [
        CourseSummary(
            **_row_to_course(r).model_dump(),
            intake_count=r.intake_count,
            active_intake_count=r.active_intake_count,
        )
        for r in rows
    ]
    return CoursePage(items=items, total=total)


async def update_course(
    engine: AsyncEngine, master_university_id: str, course_id: int, payload: CourseUpdate
) -> Course:
    existing, key = await resolve_identity(
        engine,
        master_university_id,
        payload.course_name,
        payload.degree_level,
        payload.campus,
        payload.study_mode,
        exclude_id=course_id,
    )
    if existing is not None:
        raise CourseAlreadyExistsError(existing.id)
    params = {
        "id": course_id,
        "master_university_id": master_university_id,
        **payload.model_dump(),
        "identity_key": key,
    }
    async with engine.begin() as conn:
        row = (await conn.execute(_UPDATE_COURSE, params)).first()
    if row is None:
        raise CourseNotFoundError(course_id)
    return _row_to_course(row)


# ── intakes ───────────────────────────────────────────────────────────


async def create_intake(
    engine: AsyncEngine,
    master_university_id: str,
    course_id: int,
    payload: IntakeCreate,
    *,
    source: str = "manual",
    actor: str | None = None,
) -> Intake:
    await get_course(engine, master_university_id, course_id)
    params = {
        "course_id": course_id,
        "intake_month": payload.intake_month,
        "intake_term": payload.intake_term,
        "intake_year": payload.intake_year,
        "data": payload.data.model_dump_json(),
    }
    async with engine.begin() as conn:
        row = (await conn.execute(_INSERT_INTAKE, params)).first()
        if row is None:
            existing = (await conn.execute(_SELECT_INTAKE_ID, params)).scalar_one()
            raise IntakeAlreadyExistsError(existing)
        diff = compute_data_diff(IntakeData(), payload.data)
        await conn.execute(
            _INSERT_HISTORY,
            {
                "intake_id": row.id,
                "source": source,
                "actor": actor,
                "diff": json.dumps({"created": True, "fields": diff}),
            },
        )
    return _row_to_intake(row)


async def list_intakes(
    engine: AsyncEngine, master_university_id: str, course_id: int
) -> list[Intake]:
    await get_course(engine, master_university_id, course_id)
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_INTAKES, {"course_id": course_id})).all()
    return [_row_to_intake(r) for r in rows]


async def get_intake(engine: AsyncEngine, intake_id: int) -> Intake:
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_ONE_INTAKE, {"id": intake_id})).first()
    if row is None:
        raise IntakeNotFoundError(intake_id)
    return _row_to_intake(row)


async def get_intake_university_id(engine: AsyncEngine, intake_id: int) -> str:
    async with engine.connect() as conn:
        value = (await conn.execute(_SELECT_UNIVERSITY_OF_INTAKE, {"id": intake_id})).scalar()
    if value is None:
        raise IntakeNotFoundError(intake_id)
    return str(value)


async def update_intake_data(
    engine: AsyncEngine,
    intake_id: int,
    data: IntakeData,
    *,
    source: str = "manual",
    actor: str | None = None,
    field_sources: dict[str, str] | None = None,
    provenance_extra: dict[str, dict[str, Any]] | None = None,
) -> Intake:
    """Replaces the intake's data. `field_sources` overrides `source` for
    specific fields (e.g. scrape_inherited). Every CHANGED field is stamped in
    field_provenance with its source (a manual edit also sets locked=True so
    a later scrape can never silently overwrite a human's value) and the
    diff is recorded in the history table. No change -> no write at all."""
    async with engine.begin() as conn:
        row = (await conn.execute(_SELECT_ONE_INTAKE_FOR_UPDATE, {"id": intake_id})).first()
        if row is None:
            raise IntakeNotFoundError(intake_id)
        current = _row_to_intake(row)
        diff = compute_data_diff(current.data, data)
        if not diff:
            return current
        provenance = dict(current.field_provenance)
        now = datetime.now().isoformat(timespec="seconds")
        for field in diff:
            field_source = (field_sources or {}).get(field, source)
            provenance[field] = {
                "source": field_source,
                "at": now,
                "locked": field_source == "manual",
                **(provenance_extra or {}).get(field, {}),
            }
        updated = (
            await conn.execute(
                _UPDATE_INTAKE_DATA,
                {
                    "id": intake_id,
                    "data": data.model_dump_json(),
                    "provenance": json.dumps(provenance),
                },
            )
        ).one()
        await conn.execute(
            _INSERT_HISTORY,
            {
                "intake_id": intake_id,
                "source": source,
                "actor": actor,
                "diff": json.dumps({"fields": diff}),
            },
        )
    return _row_to_intake(updated)


async def set_intake_status(
    engine: AsyncEngine,
    intake_id: int,
    status: IntakeStatus,
    reason: str | None = None,
    *,
    actor: str | None = None,
) -> Intake:
    """active <-> inactive. Never deletes. Reactivation requires that the
    data was refreshed or edited after the intake was deactivated (any
    history row newer than inactive_at) -- see ReactivationNeedsFreshDataError."""
    async with engine.begin() as conn:
        row = (await conn.execute(_SELECT_ONE_INTAKE_FOR_UPDATE, {"id": intake_id})).first()
        if row is None:
            raise IntakeNotFoundError(intake_id)
        current = _row_to_intake(row)
        if current.status == status:
            return current
        if status == "active" and current.inactive_at is not None:
            last_history = (await conn.execute(_LAST_HISTORY_AT, {"intake_id": intake_id})).scalar()
            fresh = [t for t in (last_history, current.last_refreshed_at) if t is not None]
            if not fresh or max(fresh) <= current.inactive_at:
                raise ReactivationNeedsFreshDataError()
        updated = (
            await conn.execute(
                _UPDATE_INTAKE_STATUS,
                {"id": intake_id, "status": status, "reason": reason},
            )
        ).one()
        await conn.execute(
            _INSERT_HISTORY,
            {
                "intake_id": intake_id,
                "source": "manual",
                "actor": actor,
                "diff": json.dumps({"status": {"old": current.status, "new": status}}),
            },
        )
    return _row_to_intake(updated)


async def list_intake_history(
    engine: AsyncEngine, intake_id: int, limit: int = 50
) -> list[IntakeHistoryEntry]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_HISTORY, {"intake_id": intake_id, "limit": limit})).all()
    return [
        IntakeHistoryEntry(
            id=r.id,
            intake_id=r.intake_id,
            changed_at=r.changed_at,
            source=r.source,
            actor=r.actor,
            diff=_json(r.diff),
        )
        for r in rows
    ]


async def set_intake_pushed(engine: AsyncEngine, intake_id: int, pdf_id: str) -> Intake:
    """Records which university_pdf_sources row now carries this intake's
    data. Deliberately does NOT bump updated_at, so Intake.needs_push (a live
    updated_at > pushed_at comparison) turns False right after a push."""
    async with engine.begin() as conn:
        row = (await conn.execute(_SET_INTAKE_PUSHED, {"id": intake_id, "pdf_id": pdf_id})).first()
    if row is None:
        raise IntakeNotFoundError(intake_id)
    return _row_to_intake(row)


async def resolve_identity(
    engine: AsyncEngine,
    master_university_id: str,
    course_name: str,
    degree_level: str,
    campus: str,
    study_mode: str,
    *,
    exclude_id: int | None = None,
) -> tuple[Course | None, str]:
    """(existing course this really is, or None) and the identity_key a NEW row
    would get. Same canonical base key + compatible campus = the same course;
    same base key but a clearly different campus = a separate course whose key
    carries the campus."""
    base = build_identity_key(course_name, degree_level, campus, study_mode)
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                _SELECT_COURSES_BY_BASE_KEY,
                {"master_university_id": master_university_id, "base_key": base},
            )
        ).all()
    candidates = [r for r in rows if exclude_id is None or r.id != exclude_id]
    for candidate in candidates:
        if campus_compatible(candidate.campus, campus):
            return _row_to_course(candidate), str(candidate.identity_key)
    taken = {str(c.identity_key) for c in candidates}
    if base not in taken:
        return None, base
    suffix = "-".join(sorted(campus_tokens(campus))) or "other"
    return None, f"{base}|{suffix}"


async def find_course_by_identity(
    engine: AsyncEngine,
    master_university_id: str,
    course_name: str,
    degree_level: str,
    campus: str,
    study_mode: str,
) -> Course | None:
    existing, _ = await resolve_identity(
        engine, master_university_id, course_name, degree_level, campus, study_mode
    )
    return existing


async def find_courses_by_source_url(
    engine: AsyncEngine, master_university_id: str, normalized_url: str
) -> list[Course]:
    """Courses already linked to this exact page. Lets a re-run of the same page
    land on the same course even when the AI phrases the campus / study mode
    differently this time (those free-text parts are in the identity key)."""
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_COURSE_COLUMNS} FROM course "
                    "WHERE master_university_id = :uid AND id IN ("
                    "  SELECT course_id FROM course_source WHERE normalized_url = :url)"
                    " ORDER BY id"
                ),
                {"uid": master_university_id, "url": normalized_url},
            )
        ).all()
    return [_row_to_course(r) for r in rows]


async def find_intake(
    engine: AsyncEngine,
    course_id: int,
    intake_month: int | None,
    intake_year: int,
    intake_term: str | None = None,
) -> Intake | None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                _SELECT_INTAKE_BY_MONTH,
                {
                    "course_id": course_id,
                    "intake_month": intake_month,
                    "intake_term": intake_term,
                    "intake_year": intake_year,
                },
            )
        ).first()
    return _row_to_intake(row) if row else None


async def mark_intake_refresh_result(
    engine: AsyncEngine, intake_id: int, state: str, error: str | None = None
) -> None:
    """Records how the last refresh went. last_refreshed_at only advances on
    state == 'ok': a failed attempt must never count as fresh data (it would
    otherwise unlock reactivation of a stale intake)."""
    async with engine.begin() as conn:
        await conn.execute(_MARK_REFRESH_RESULT, {"id": intake_id, "state": state, "error": error})


async def upsert_course_source(
    engine: AsyncEngine,
    course_id: int,
    url: str,
    normalized_url: str,
    *,
    role: str = "course_page",
    state: str = "ok",
    content_hash: str | None = None,
    error: str | None = None,
    intake_id: int | None = None,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _UPSERT_COURSE_SOURCE,
            {
                "course_id": course_id,
                "intake_id": intake_id,
                "url": url,
                "normalized_url": normalized_url,
                "role": role,
                "state": state,
                "content_hash": content_hash,
                "error": error,
            },
        )
