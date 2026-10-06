"""Course-wise PDF data sheets — structured per-course fields the data
team maintains directly (full CRUD), never a rendered/stored PDF. See
course_pdf.py for turning these fields into a downloadable PDF, always
computed fresh from the current row at request time.

Deliberately hard-delete only, no lifecycle status column for the row's
own fields: unlike university_whitelist_urls/university_pdf_sources, a
course entry's own JSONB data feeds no chunk/Pinecone pipeline, so a
soft-delete flag there would be unused ceremony (CONFIRMED design
decision). As of pushed_pdf_source_id below, a row CAN now indirectly
reach that pipeline via a pushed PDF -- deleting a row with one set must
also flag that university_pdf_sources row (the caller's job: this module
returns the pdf_source_id so app/api/routes/course_entries.py can do it).

source/crm_last_seen_at/pending_removal support the CRM-sync pipeline
(bulk-imported/synced rows, app/services/course_entry_import.py): only
source='crm' rows are ever eligible for pending_removal -- a
source='manual' row (built one at a time via CourseEntryForm) is
permanently outside that flow no matter what any sync sees or doesn't see.
"""

import json
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, computed_field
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
    # Explicit "reviewed, genuinely none" marker -- distinct from an empty
    # scholarships list, which by itself just means "not entered yet" (see
    # compute_course_fill_percentage). A manual-only flag: build_fields
    # (CRM sync) never sets this True, and merge_course_fields always
    # keeps whatever's already on file, same as important_dates/enrolment
    # below -- a human confirming "no scholarship" must never be silently
    # reset back to False by a later sync.
    no_scholarship: bool = False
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
    # CRM-sync pipeline fields (migration 82f4502070c3) -- default to the
    # pre-CRM-sync shape (a lone manually-created row, never pushed
    # anywhere) so every existing caller/test constructing a CourseEntry
    # without them keeps working unchanged.
    source: str = "manual"
    crm_last_seen_at: datetime | None = None
    pending_removal: bool = False
    pushed_pdf_source_id: str | None = None
    pushed_at: datetime | None = None
    # Real-CRM-sync identity fields (migration 8b35c5b180c3). crm_course_id
    # is the CRM's own stable per-row id -- ONLY set on rows created/matched
    # via a CRM sync, None for manually-created rows. last_downloaded_at
    # drives the New/Updated badge (see `badge` below): None until this
    # specific course's PDF (or the whole-university ZIP) has been
    # downloaded at least once.
    crm_course_id: int | None = None
    last_downloaded_at: datetime | None = None
    # migration dceef5764d14 -- WHICH real CRM university this came from,
    # independent of master_university_id (which production university
    # it's currently attached to; the two can disagree if a mapping was
    # ever wrong). Lets a corrected mapping find and remove exactly the
    # right stale rows -- see delete_crm_sourced_entries_by_crm_university_id.
    crm_university_id: int | None = None
    # migration f1a9c3d7e825 -- how many CONSECUTIVE syncs in a row have
    # marked this row pending_removal without it reappearing (see
    # sync_crm_seen below). Read only by the autonomous pipeline agent's
    # cleanup stage to decide on auto-delete; the existing manual
    # "human confirms, never auto-deletes" flow is unaffected by this field.
    consecutive_missed_syncs: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def badge(self) -> Literal["new", "updated"] | None:
        """Never downloaded -> "new". Downloaded once, then edited again
        since -> "updated". Downloaded and unchanged since -> None. Purely
        a live comparison of two real timestamps, never a separate stored
        flag that could drift out of sync with them."""
        if self.last_downloaded_at is None:
            return "new"
        if self.updated_at > self.last_downloaded_at:
            return "updated"
        return None


CourseFillStatus = Literal["not_filled", "partial", "complete"]
UniversityCoursePdfStatus = Literal["pending", "partially_complete", "complete"]

# The "counted" fields for course-level fill-status (design finalized
# 2026-09-27, after an earlier, narrower version was tried and explicitly
# rejected): literally EVERY field except course_name/degree_level counts
# now -- scholarships, deposit, accommodation, every deadline/date field,
# country-specific requirements, required documents, additional
# requirements, and programme_period ALL have to be filled in for a
# course to read as "complete". A course can be genuinely missing some of
# these (no scholarship, no known induction date yet) -- that's fine, it
# just means "partial" until someone confirms/fills them, which is
# exactly the intended signal: complete is a real claim that every field
# has been looked at, not just the ones this system used to consider
# "important". course_name/degree_level are still excluded -- they're
# identity fields required just to create the row at all (build_fields
# raises RowSkipped before either can ever be blank), so counting them
# would mean a freshly-created course could never actually read as 0%
# ("not_filled"), which is exactly the state a brand-new synced-but-empty
# course must reach for the university-level `pending` status to trigger
# correctly.
_COUNTED_FIELD_COUNT = 25


def _course_details_filled(cd: CourseDetails) -> int:
    filled = 0
    if cd.duration.strip():
        filled += 1
    if cd.intakes and cd.intakes != ["Not specified"]:
        filled += 1
    if cd.study_mode.strip():
        filled += 1
    if cd.campus.strip():
        filled += 1
    if cd.programme_period.strip():
        filled += 1
    return filled


def _entry_requirements_filled(er: EntryRequirements) -> int:
    filled = 0
    if er.academic.strip():
        filled += 1
    if er.english_test_type:
        filled += 1
    if er.english_min_score is not None:
        filled += 1
    if er.english_notes:
        filled += 1
    if er.country_specific_requirements:
        filled += 1
    if er.required_documents:
        filled += 1
    if er.additional_requirements:
        filled += 1
    return filled


def _fees_filled(fees: Fees) -> int:
    filled = 0
    # tuition_annual_gbp: 0 is build_fields'/merge's own "no data" sentinel
    # (see course_entry_import.py), never a real fact, so only a real
    # positive amount counts as filled.
    if fees.tuition_annual_gbp > 0:
        filled += 1
    # deposit_amount_gbp is int | None (unlike tuition) -- it has a real
    # "not yet entered" state (None) distinct from "confirmed zero
    # deposit" (0), so any non-None value counts, including a real 0.
    if fees.deposit_amount_gbp is not None:
        filled += 1
    if fees.deposit_notes:
        filled += 1
    return filled


def _accommodation_filled(acc: Accommodation) -> int:
    filled = 0
    if acc.university_accommodation:
        filled += 1
    if acc.private_accommodation:
        filled += 1
    return filled


def _important_dates_filled(dates: ImportantDates) -> int:
    return sum(
        1
        for d in (
            dates.application_deadline,
            dates.scholarship_deadline,
            dates.deposit_deadline,
            dates.cas_deadline,
        )
        if d is not None
    )


def _enrolment_filled(enrolment: Enrolment) -> int:
    return sum(
        1
        for d in (
            enrolment.induction_date,
            enrolment.course_start_date,
            enrolment.latest_arrival_date,
        )
        if d is not None
    )


def compute_course_fill_percentage(fields: CourseEntryFields) -> int:
    filled = _course_details_filled(fields.course_details)
    filled += _entry_requirements_filled(fields.entry_requirements)
    filled += _fees_filled(fields.fees)
    # "Filled" here means "reviewed" -- either a real scholarship was
    # entered, or a human explicitly confirmed there genuinely isn't one
    # (no_scholarship). An empty list with no_scholarship still False just
    # means nobody has looked at this yet.
    if fields.scholarships or fields.no_scholarship:
        filled += 1
    filled += _accommodation_filled(fields.accommodation)
    filled += _important_dates_filled(fields.important_dates)
    filled += _enrolment_filled(fields.enrolment)
    return round(100 * filled / _COUNTED_FIELD_COUNT)


def list_missing_course_fields(fields: CourseEntryFields) -> dict[str, list[str]]:
    """Which of the 25 counted sub-fields (see _COUNTED_FIELD_COUNT above)
    are currently blank, grouped by CourseEntryFields' own 6 sub-categories
    -- the autonomous pipeline agent's missing-field research batches one
    search+fetch+extract call per category rather than per leaf field (a
    university's tuition page typically covers deposit+tuition together),
    so the grouping is the useful unit here, not just a flat list. Mirrors
    _course_details_filled/_entry_requirements_filled/etc.'s conditions
    exactly, inverted. Deliberately excludes scholarships/no_scholarship --
    see app.services.course_field_research's own docstring for why a
    negative search result must never set no_scholarship=True."""
    missing: dict[str, list[str]] = {}

    cd = fields.course_details
    cd_missing: list[str] = []
    if not cd.duration.strip():
        cd_missing.append("course_details.duration")
    if not cd.intakes or cd.intakes == ["Not specified"]:
        cd_missing.append("course_details.intakes")
    if not cd.study_mode.strip():
        cd_missing.append("course_details.study_mode")
    if not cd.campus.strip():
        cd_missing.append("course_details.campus")
    if not cd.programme_period.strip():
        cd_missing.append("course_details.programme_period")
    if cd_missing:
        missing["course_details"] = cd_missing

    er = fields.entry_requirements
    er_missing: list[str] = []
    if not er.academic.strip():
        er_missing.append("entry_requirements.academic")
    if not er.english_test_type:
        er_missing.append("entry_requirements.english_test_type")
    if er.english_min_score is None:
        er_missing.append("entry_requirements.english_min_score")
    if not er.english_notes:
        er_missing.append("entry_requirements.english_notes")
    if not er.country_specific_requirements:
        er_missing.append("entry_requirements.country_specific_requirements")
    if not er.required_documents:
        er_missing.append("entry_requirements.required_documents")
    if not er.additional_requirements:
        er_missing.append("entry_requirements.additional_requirements")
    if er_missing:
        missing["entry_requirements"] = er_missing

    fees = fields.fees
    fees_missing: list[str] = []
    if fees.tuition_annual_gbp <= 0:
        fees_missing.append("fees.tuition_annual_gbp")
    if fees.deposit_amount_gbp is None:
        fees_missing.append("fees.deposit_amount_gbp")
    if not fees.deposit_notes:
        fees_missing.append("fees.deposit_notes")
    if fees_missing:
        missing["fees"] = fees_missing

    acc = fields.accommodation
    acc_missing: list[str] = []
    if not acc.university_accommodation:
        acc_missing.append("accommodation.university_accommodation")
    if not acc.private_accommodation:
        acc_missing.append("accommodation.private_accommodation")
    if acc_missing:
        missing["accommodation"] = acc_missing

    dates = fields.important_dates
    dates_missing: list[str] = []
    if dates.application_deadline is None:
        dates_missing.append("important_dates.application_deadline")
    if dates.scholarship_deadline is None:
        dates_missing.append("important_dates.scholarship_deadline")
    if dates.deposit_deadline is None:
        dates_missing.append("important_dates.deposit_deadline")
    if dates.cas_deadline is None:
        dates_missing.append("important_dates.cas_deadline")
    if dates_missing:
        missing["important_dates"] = dates_missing

    enrolment = fields.enrolment
    enrolment_missing: list[str] = []
    if enrolment.induction_date is None:
        enrolment_missing.append("enrolment.induction_date")
    if enrolment.course_start_date is None:
        enrolment_missing.append("enrolment.course_start_date")
    if enrolment.latest_arrival_date is None:
        enrolment_missing.append("enrolment.latest_arrival_date")
    if enrolment_missing:
        missing["enrolment"] = enrolment_missing

    return missing


def compute_course_fill_status(fields: CourseEntryFields) -> CourseFillStatus:
    pct = compute_course_fill_percentage(fields)
    if pct <= 0:
        return "not_filled"
    if pct >= 100:
        return "complete"
    return "partial"


def compute_university_course_pdf_status(entries: list["CourseEntry"]) -> UniversityCoursePdfStatus:
    """Fully automatic, never manually overridden (final 2026-09-26
    design): `pending` if any course is entirely unfilled (or there are no
    courses at all), `complete` only when EVERY course's EVERY counted
    field is filled, `partially_complete` otherwise. Adding/removing a
    course naturally reverts this downward on its own (a new 0%-course
    forces `pending`) since this is always recomputed from the CURRENT
    full set of entries, never patched incrementally."""
    if not entries:
        return "pending"
    statuses = [compute_course_fill_status(e.fields) for e in entries]
    if any(s == "not_filled" for s in statuses):
        return "pending"
    if all(s == "complete" for s in statuses):
        return "complete"
    return "partially_complete"


class CourseEntryNotFoundError(Exception):
    def __init__(self, entry_id: int) -> None:
        super().__init__(f"course entry {entry_id!r} does not exist for this university")
        self.entry_id = entry_id


def dedup_key(course_name: str, degree_level: str) -> tuple[str, str]:
    """The canonical "is this the same course" identity -- normalized
    (whitespace-collapsed, lowercased) course_name + degree_level. Single
    definition shared by course_entry_import.py's duplicate/update
    detection and sync_crm_seen's removal detection below; never
    reimplemented per-caller, so the two can never quietly drift apart on
    what "the same course" means."""
    return (" ".join(course_name.strip().lower().split()), degree_level.strip().lower())


_COURSE_ENTRY_COLUMNS = """
    id, master_university_id, course_name, degree_level, fields, created_at, updated_at,
    source, crm_last_seen_at, pending_removal, pushed_pdf_source_id, pushed_at,
    crm_course_id, last_downloaded_at, crm_university_id, consecutive_missed_syncs
    """

_INSERT_COURSE_ENTRY = text(f"""
    INSERT INTO university_pdf_course_entries
        (master_university_id, course_name, degree_level, fields, source, crm_course_id,
         crm_university_id)
    VALUES
        (:master_university_id, :course_name, :degree_level, CAST(:fields AS JSONB), :source,
         :crm_course_id, :crm_university_id)
    RETURNING {_COURSE_ENTRY_COLUMNS}
    """)

_SELECT_COURSE_ENTRIES = text(f"""
    SELECT {_COURSE_ENTRY_COLUMNS}
    FROM university_pdf_course_entries
    WHERE master_university_id = :master_university_id
    ORDER BY course_name, id
    """)

_SELECT_ONE_COURSE_ENTRY = text(f"""
    SELECT {_COURSE_ENTRY_COLUMNS}
    FROM university_pdf_course_entries
    WHERE id = :id AND master_university_id = :master_university_id
    """)

_UPDATE_COURSE_ENTRY = text(f"""
    UPDATE university_pdf_course_entries
    SET course_name = :course_name, degree_level = :degree_level, fields = CAST(:fields AS JSONB),
        updated_at = CURRENT_TIMESTAMP,
        crm_course_id = COALESCE(:crm_course_id, crm_course_id),
        crm_university_id = COALESCE(:crm_university_id, crm_university_id)
    WHERE id = :id AND master_university_id = :master_university_id
    RETURNING {_COURSE_ENTRY_COLUMNS}
    """)

_MARK_DOWNLOADED = text("""
    UPDATE university_pdf_course_entries
    SET last_downloaded_at = CURRENT_TIMESTAMP
    WHERE id = :id AND master_university_id = :master_university_id
    """)

_DELETE_COURSE_ENTRY = text("""
    DELETE FROM university_pdf_course_entries
    WHERE id = :id AND master_university_id = :master_university_id
    RETURNING id, pushed_pdf_source_id
    """)

_DELETE_CRM_SOURCED_BY_CRM_UNIVERSITY = text(f"""
    DELETE FROM university_pdf_course_entries
    WHERE crm_university_id = :crm_university_id AND source = 'crm'
    RETURNING {_COURSE_ENTRY_COLUMNS}
    """)

_SET_PUSHED_PDF_SOURCE = text(f"""
    UPDATE university_pdf_course_entries
    SET pushed_pdf_source_id = :pdf_source_id, pushed_at = CURRENT_TIMESTAMP
    WHERE id = :id AND master_university_id = :master_university_id
    RETURNING {_COURSE_ENTRY_COLUMNS}
    """)

_DISMISS_PENDING_REMOVAL = text(f"""
    UPDATE university_pdf_course_entries
    SET pending_removal = FALSE
    WHERE id = :id AND master_university_id = :master_university_id
    RETURNING {_COURSE_ENTRY_COLUMNS}
    """)

_MARK_CRM_SEEN = text("""
    UPDATE university_pdf_course_entries
    SET crm_last_seen_at = CURRENT_TIMESTAMP, pending_removal = FALSE,
        consecutive_missed_syncs = 0
    WHERE id = :id
    """)

_MARK_CRM_MISSING = text("""
    UPDATE university_pdf_course_entries
    SET pending_removal = TRUE, consecutive_missed_syncs = consecutive_missed_syncs + 1
    WHERE id = :id
    """)

_SELECT_NEEDING_SCRAPE_PUSH = text(f"""
    SELECT {_COURSE_ENTRY_COLUMNS}
    FROM university_pdf_course_entries
    WHERE master_university_id = :master_university_id
      AND (pushed_at IS NULL OR updated_at > pushed_at)
    ORDER BY course_name, id
    """)

_SELECT_UNIVERSITY_NAME = text("""
    SELECT university_name FROM university_metadata
    WHERE master_university_id = :master_university_id
    """)

_SELECT_UNIVERSITIES_FOR_PICKER = text("""
    SELECT
        um.master_university_id,
        um.university_name,
        um.course_pdf_status,
        COUNT(ce.id) AS course_entry_count,
        COUNT(ce.id) FILTER (WHERE ce.last_downloaded_at IS NULL) AS new_course_count
    FROM university_metadata um
    LEFT JOIN university_pdf_course_entries ce
        ON ce.master_university_id = um.master_university_id
    GROUP BY
        um.master_university_id, um.university_name, um.course_pdf_status
    ORDER BY um.university_name
    """)

_UPDATE_COURSE_PDF_STATUS = text("""
    UPDATE university_metadata
    SET course_pdf_status = :status
    WHERE master_university_id = :master_university_id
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
        source=row.source,
        crm_last_seen_at=row.crm_last_seen_at,
        pending_removal=row.pending_removal,
        pushed_pdf_source_id=row.pushed_pdf_source_id,
        pushed_at=row.pushed_at,
        crm_course_id=row.crm_course_id,
        last_downloaded_at=row.last_downloaded_at,
        crm_university_id=row.crm_university_id,
        consecutive_missed_syncs=row.consecutive_missed_syncs,
    )


async def _recompute_course_pdf_status(conn: Any, master_university_id: str) -> None:
    """Recomputes university_metadata.course_pdf_status from the CURRENT
    full set of course entries -- called inside the same transaction as
    every create/update/delete, so the stored status can never drift from
    the data it describes (no separate "mark stale" step to forget)."""
    rows = (
        await conn.execute(_SELECT_COURSE_ENTRIES, {"master_university_id": master_university_id})
    ).all()
    entries = [_row_to_entry(row) for row in rows]
    new_status = compute_university_course_pdf_status(entries)
    await conn.execute(
        _UPDATE_COURSE_PDF_STATUS,
        {"master_university_id": master_university_id, "status": new_status},
    )


async def create_course_entry(
    engine: AsyncEngine,
    master_university_id: str,
    fields: CourseEntryFields,
    source: str = "manual",
    crm_course_id: int | None = None,
    crm_university_id: int | None = None,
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
                    "source": source,
                    "crm_course_id": crm_course_id,
                    "crm_university_id": crm_university_id,
                },
            )
        ).one()
        # A new course changes the fill-status picture -- recompute
        # atomically with the insert rather than as a separate step that
        # could be skipped.
        await _recompute_course_pdf_status(conn, master_university_id)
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
    engine: AsyncEngine,
    master_university_id: str,
    entry_id: int,
    fields: CourseEntryFields,
    crm_course_id: int | None = None,
    crm_university_id: int | None = None,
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
                    "crm_course_id": crm_course_id,
                    "crm_university_id": crm_university_id,
                },
            )
        ).first()
        if row is None:
            raise CourseEntryNotFoundError(entry_id)
        # Same reasoning as create_course_entry: an edit changes the
        # fill-status picture (note: this alone never forces status
        # DOWNWARD by itself beyond what the new field values actually
        # imply -- it's a pure recompute, not a reset-then-hope-it's-
        # refilled step).
        await _recompute_course_pdf_status(conn, master_university_id)
    return _row_to_entry(row)


async def delete_course_entry(
    engine: AsyncEngine, master_university_id: str, entry_id: int
) -> str | None:
    """Returns the deleted row's pushed_pdf_source_id (or None) -- the
    caller (course_entries route) still owns flagging that
    university_pdf_sources row via pdf_sources.flag_pdf_removed, since that
    needs Pinecone/settings this module deliberately doesn't depend on. A
    deleted course whose PDF was already pushed to the scrape pipeline and
    is left un-flagged would leave stale, now-nonexistent-course content
    live in Pinecone forever."""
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
        # an edit does -- same recompute, same reasoning.
        await _recompute_course_pdf_status(conn, master_university_id)
    return row.pushed_pdf_source_id


async def delete_crm_sourced_entries_by_crm_university_id(
    engine: AsyncEngine, crm_university_id: int
) -> list[CourseEntry]:
    """Wipes every CRM-sourced course entry tagged with this real CRM
    university (crm_university_id), wherever it's currently sitting --
    used when an admin corrects course_import_university_mapping's
    decision for a group to a DIFFERENT production university (see
    course_entry_import.update_mapping): whatever was imported under the
    old, wrong mapping is now definitively stale, and a fresh sync/commit
    under the corrected mapping recreates it properly. Matched by
    crm_university_id, never by name or by which university it's
    currently under, so manually-created rows (crm_university_id always
    NULL) can never be touched by this, and it's precise even if the
    wrong mapping had already been committed to production data.
    Returns the deleted rows so the caller can cascade any
    pushed_pdf_source_id flags (this module doesn't depend on Pinecone/
    settings, same reasoning as delete_course_entry above)."""
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                _DELETE_CRM_SOURCED_BY_CRM_UNIVERSITY, {"crm_university_id": crm_university_id}
            )
        ).all()
        entries = [_row_to_entry(row) for row in rows]
        for master_university_id in {e.master_university_id for e in entries}:
            await _recompute_course_pdf_status(conn, master_university_id)
    return entries


async def set_pushed_pdf_source(
    engine: AsyncEngine, master_university_id: str, entry_id: int, pdf_source_id: str
) -> CourseEntry:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _SET_PUSHED_PDF_SOURCE,
                {
                    "id": entry_id,
                    "master_university_id": master_university_id,
                    "pdf_source_id": pdf_source_id,
                },
            )
        ).first()
    if row is None:
        raise CourseEntryNotFoundError(entry_id)
    return _row_to_entry(row)


async def dismiss_pending_removal(
    engine: AsyncEngine, master_university_id: str, entry_id: int
) -> CourseEntry:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _DISMISS_PENDING_REMOVAL,
                {"id": entry_id, "master_university_id": master_university_id},
            )
        ).first()
    if row is None:
        raise CourseEntryNotFoundError(entry_id)
    return _row_to_entry(row)


async def list_pending_removal(engine: AsyncEngine, master_university_id: str) -> list[CourseEntry]:
    entries = await list_course_entries(engine, master_university_id)
    return [e for e in entries if e.pending_removal]


async def list_entries_needing_scrape_push(
    engine: AsyncEngine, master_university_id: str
) -> list[CourseEntry]:
    """Entries edited since they were last pushed to scrape (pushed_at NULL
    or older than updated_at) -- the autonomous pipeline agent's push
    selection, deliberately a real DB-state query rather than an in-memory
    "what did this run just touch" set. This is what makes a post-crash
    re-run of the agent cheap: an entry whose fields got filled by a
    crashed run but never reached scrape is still correctly picked up here
    (updated_at moved, pushed_at didn't), while an entry already pushed and
    unchanged since is correctly left alone (no wasted re-scrape cost)."""
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                _SELECT_NEEDING_SCRAPE_PUSH, {"master_university_id": master_university_id}
            )
        ).all()
    return [_row_to_entry(row) for row in rows]


async def sync_crm_seen(
    engine: AsyncEngine, master_university_id: str, seen_crm_ids: set[int]
) -> None:
    """For the CRM-sync removal-detection flow: given the set of real CRM
    course-detail record ids a sync just saw for this university, mark
    every source='crm' row whose crm_course_id is in that set as freshly
    seen (clearing any earlier pending_removal -- CRM listing it again
    means whatever removed it before was transient), and flag every
    source='crm' row that did NOT show up this time as pending_removal
    (never auto-deleted -- a human confirms via delete_course_entry, or
    dismisses via dismiss_pending_removal). Keyed on crm_course_id, NOT
    dedup_key(course_name, degree_level): real CRM data confirmed the same
    course name can legitimately repeat for one university with different
    fees, so name-based matching would misidentify which row a sync
    result actually corresponds to. A source='crm' row with no
    crm_course_id (pre-real-CRM legacy data) is left untouched either way
    -- there's nothing in seen_crm_ids that could ever correctly match it.
    Never touches source='manual' rows."""
    entries = await list_course_entries(engine, master_university_id)
    async with engine.begin() as conn:
        for entry in entries:
            if entry.source != "crm" or entry.crm_course_id is None:
                continue
            if entry.crm_course_id in seen_crm_ids:
                await conn.execute(_MARK_CRM_SEEN, {"id": entry.id})
            else:
                await conn.execute(_MARK_CRM_MISSING, {"id": entry.id})


async def mark_course_downloaded(
    engine: AsyncEngine, master_university_id: str, entry_id: int
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _MARK_DOWNLOADED, {"id": entry_id, "master_university_id": master_university_id}
        )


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
            "course_pdf_status": row.course_pdf_status,
            "course_entry_count": row.course_entry_count,
            "new_course_count": row.new_course_count,
        }
        for row in rows
    ]
