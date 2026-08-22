"""Course-wise PDF data sheets — structured per-course fields the data
team maintains directly (full CRUD), never a rendered/stored PDF. See
course_pdf.py for turning these fields into a downloadable PDF, always
computed fresh from the current row at request time.

Deliberately hard-delete only, no status column: unlike
university_whitelist_urls/university_pdf_sources, a course entry feeds
no chunk/Pinecone pipeline at all -- there's nothing to flag or cascade,
so a soft-delete flag would be unused ceremony borrowed from a
different problem shape (CONFIRMED design decision, not the default
flag-don't-delete convention those two tables use).
"""

import json
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import universities


class CourseDetails(BaseModel):
    course_name: str = Field(max_length=255)
    degree_level: str = Field(max_length=100)
    duration: str = Field(max_length=255)
    intakes: list[str] = Field(min_length=1)
    study_mode: str = Field(max_length=100)
    campus: str = Field(max_length=255)
    # Free text, e.g. "Undergraduate Programmes 2026-27" -- forms the PDF's
    # top heading alongside the university name. Defaults to "" (not
    # required) so real, existing course entries created before this field
    # existed still parse correctly -- no migration/backfill needed since
    # this whole object is one JSONB blob (see course_pdf.py's own heading
    # logic for how an empty value is handled: the university name is
    # shown alone rather than with a trailing "-- ").
    programme_period: str = Field(default="", max_length=255)


class EntryRequirements(BaseModel):
    # Free text, e.g. "60%" or "2:1" -- NOT a raw GPA number (admin-facing
    # hint lives on the frontend form; enforced here only as a length cap).
    academic: str = Field(max_length=1000)
    english_test_type: str | None = Field(default=None, max_length=20)
    english_min_score: float | None = None
    english_notes: str | None = Field(default=None, max_length=500)
    country_specific_requirements: str | None = Field(default=None, max_length=2000)
    required_documents: list[str] = Field(default_factory=list)
    additional_requirements: str | None = Field(default=None, max_length=2000)


class Fees(BaseModel):
    tuition_annual_gbp: int = Field(ge=0)
    deposit_amount_gbp: int | None = Field(default=None, ge=0)
    deposit_notes: str | None = Field(default=None, max_length=500)


class Scholarship(BaseModel):
    name: str = Field(max_length=255)
    eligibility: str = Field(max_length=2000)
    amount: str = Field(max_length=255)
    deadline: date | None = None


class Accommodation(BaseModel):
    university_accommodation: str | None = Field(default=None, max_length=2000)
    private_accommodation: str | None = Field(default=None, max_length=2000)


class ImportantDates(BaseModel):
    application_deadline: date | None = None
    scholarship_deadline: date | None = None
    deposit_deadline: date | None = None
    cas_deadline: date | None = None


class Enrolment(BaseModel):
    induction_date: date | None = None
    course_start_date: date | None = None
    latest_arrival_date: date | None = None


class CourseEntryFields(BaseModel):
    """Everything except identity/audit columns -- persisted as one JSONB
    blob, same shape as extracted_profile/confirmed_profile/
    ai_merged_profile elsewhere in this codebase."""

    course_details: CourseDetails
    entry_requirements: EntryRequirements
    fees: Fees
    scholarships: list[Scholarship] = Field(default_factory=list)
    accommodation: Accommodation
    important_dates: ImportantDates
    enrolment: Enrolment


class CourseEntry(BaseModel):
    id: int
    master_university_id: str
    course_name: str
    degree_level: str
    fields: CourseEntryFields
    created_at: datetime
    updated_at: datetime


class CoursePdfStatus(BaseModel):
    """Shared, university-level tracking markers for the course-PDF
    picker page -- not per-user (see university_metadata.
    course_pdf_completed/course_pdf_downloaded in docs/schema.sql)."""

    completed: bool
    downloaded: bool


class CourseEntryNotFoundError(Exception):
    def __init__(self, entry_id: int) -> None:
        super().__init__(f"course entry {entry_id!r} does not exist for this university")
        self.entry_id = entry_id


_INSERT_COURSE_ENTRY = text("""
    INSERT INTO university_pdf_course_entries
        (master_university_id, course_name, degree_level, fields)
    VALUES (:master_university_id, :course_name, :degree_level, CAST(:fields AS JSONB))
    RETURNING id, master_university_id, course_name, degree_level, fields, created_at, updated_at
    """)

_SELECT_COURSE_ENTRIES = text("""
    SELECT id, master_university_id, course_name, degree_level, fields, created_at, updated_at
    FROM university_pdf_course_entries
    WHERE master_university_id = :master_university_id
    ORDER BY course_name, id
    """)

_SELECT_ONE_COURSE_ENTRY = text("""
    SELECT id, master_university_id, course_name, degree_level, fields, created_at, updated_at
    FROM university_pdf_course_entries
    WHERE id = :id AND master_university_id = :master_university_id
    """)

_UPDATE_COURSE_ENTRY = text("""
    UPDATE university_pdf_course_entries
    SET course_name = :course_name, degree_level = :degree_level, fields = CAST(:fields AS JSONB),
        updated_at = CURRENT_TIMESTAMP
    WHERE id = :id AND master_university_id = :master_university_id
    RETURNING id, master_university_id, course_name, degree_level, fields, created_at, updated_at
    """)

_DELETE_COURSE_ENTRY = text("""
    DELETE FROM university_pdf_course_entries
    WHERE id = :id AND master_university_id = :master_university_id
    RETURNING id
    """)

_SELECT_UNIVERSITY_NAME = text("""
    SELECT university_name FROM university_metadata
    WHERE master_university_id = :master_university_id
    """)

_SELECT_UNIVERSITIES_FOR_PICKER = text("""
    SELECT
        um.master_university_id,
        um.university_name,
        um.course_pdf_completed,
        um.course_pdf_downloaded,
        COUNT(ce.id) AS course_entry_count
    FROM university_metadata um
    LEFT JOIN university_pdf_course_entries ce ON ce.master_university_id = um.master_university_id
    GROUP BY um.master_university_id, um.university_name, um.course_pdf_completed, um.course_pdf_downloaded
    ORDER BY um.university_name
    """)

_RESET_COURSE_PDF_STATUS = text("""
    UPDATE university_metadata
    SET course_pdf_completed = FALSE, course_pdf_downloaded = FALSE
    WHERE master_university_id = :master_university_id
    """)

_SET_COURSE_PDF_COMPLETED = text("""
    UPDATE university_metadata
    SET course_pdf_completed = :completed
    WHERE master_university_id = :master_university_id
    RETURNING course_pdf_completed, course_pdf_downloaded
    """)

_SET_COURSE_PDF_DOWNLOADED = text("""
    UPDATE university_metadata
    SET course_pdf_downloaded = :downloaded
    WHERE master_university_id = :master_university_id
    RETURNING course_pdf_completed, course_pdf_downloaded
    """)


def _parse_fields(raw: Any) -> CourseEntryFields:
    parsed = json.loads(raw) if isinstance(raw, str) else dict(raw)
    return CourseEntryFields.model_validate(parsed)


def _row_to_entry(row: Any) -> CourseEntry:
    return CourseEntry(
        id=row.id,
        master_university_id=row.master_university_id,
        course_name=row.course_name,
        degree_level=row.degree_level,
        fields=_parse_fields(row.fields),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def create_course_entry(
    engine: AsyncEngine, master_university_id: str, fields: CourseEntryFields
) -> CourseEntry:
    if not await universities.university_exists(engine, master_university_id):
        raise universities.UniversityNotFoundError(master_university_id)
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _INSERT_COURSE_ENTRY,
                {
                    "master_university_id": master_university_id,
                    "course_name": fields.course_details.course_name,
                    "degree_level": fields.course_details.degree_level,
                    "fields": fields.model_dump_json(),
                },
            )
        ).one()
        # A new course entry means "Completed"/"Downloaded" no longer
        # reflect the current data -- reset atomically with the insert
        # rather than as a separate step that could be skipped.
        await conn.execute(_RESET_COURSE_PDF_STATUS, {"master_university_id": master_university_id})
    return _row_to_entry(row)


async def list_course_entries(engine: AsyncEngine, master_university_id: str) -> list[CourseEntry]:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                _SELECT_COURSE_ENTRIES, {"master_university_id": master_university_id}
            )
        ).all()
    return [_row_to_entry(row) for row in rows]


async def get_course_entry(
    engine: AsyncEngine, master_university_id: str, entry_id: int
) -> CourseEntry:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                _SELECT_ONE_COURSE_ENTRY,
                {"id": entry_id, "master_university_id": master_university_id},
            )
        ).first()
    if row is None:
        raise CourseEntryNotFoundError(entry_id)
    return _row_to_entry(row)


async def update_course_entry(
    engine: AsyncEngine, master_university_id: str, entry_id: int, fields: CourseEntryFields
) -> CourseEntry:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _UPDATE_COURSE_ENTRY,
                {
                    "id": entry_id,
                    "master_university_id": master_university_id,
                    "course_name": fields.course_details.course_name,
                    "degree_level": fields.course_details.degree_level,
                    "fields": fields.model_dump_json(),
                },
            )
        ).first()
        if row is None:
            raise CourseEntryNotFoundError(entry_id)
        # Same reasoning as create_course_entry: an edit invalidates
        # whatever "Completed"/"Downloaded" previously claimed.
        await conn.execute(_RESET_COURSE_PDF_STATUS, {"master_university_id": master_university_id})
    return _row_to_entry(row)


async def delete_course_entry(
    engine: AsyncEngine, master_university_id: str, entry_id: int
) -> None:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _DELETE_COURSE_ENTRY,
                {"id": entry_id, "master_university_id": master_university_id},
            )
        ).first()
        if row is None:
            raise CourseEntryNotFoundError(entry_id)
        # A deleted course entry changes the ZIP's contents exactly like
        # an edit does -- same reset, same reasoning.
        await conn.execute(_RESET_COURSE_PDF_STATUS, {"master_university_id": master_university_id})


async def get_university_name(engine: AsyncEngine, master_university_id: str) -> str:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                _SELECT_UNIVERSITY_NAME, {"master_university_id": master_university_id}
            )
        ).first()
    if row is None:
        raise universities.UniversityNotFoundError(master_university_id)
    return row.university_name


async def list_universities_for_picker(engine: AsyncEngine) -> list[dict[str, Any]]:
    """Minimal id+name(+status) list for the standalone /course-entries
    page's own university picker -- deliberately not
    overview.list_universities() (requires universities:read, returns
    far more than a course-entries-only role should see)."""
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_UNIVERSITIES_FOR_PICKER)).all()
    return [
        {
            "master_university_id": row.master_university_id,
            "university_name": row.university_name,
            "course_pdf_completed": row.course_pdf_completed,
            "course_pdf_downloaded": row.course_pdf_downloaded,
            "course_entry_count": row.course_entry_count,
        }
        for row in rows
    ]


async def set_completed(
    engine: AsyncEngine, master_university_id: str, completed: bool
) -> CoursePdfStatus:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _SET_COURSE_PDF_COMPLETED,
                {"master_university_id": master_university_id, "completed": completed},
            )
        ).first()
    if row is None:
        raise universities.UniversityNotFoundError(master_university_id)
    return CoursePdfStatus(completed=row.course_pdf_completed, downloaded=row.course_pdf_downloaded)


async def set_downloaded(
    engine: AsyncEngine, master_university_id: str, downloaded: bool
) -> CoursePdfStatus:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _SET_COURSE_PDF_DOWNLOADED,
                {"master_university_id": master_university_id, "downloaded": downloaded},
            )
        ).first()
    if row is None:
        raise universities.UniversityNotFoundError(master_university_id)
    return CoursePdfStatus(completed=row.course_pdf_completed, downloaded=row.course_pdf_downloaded)
