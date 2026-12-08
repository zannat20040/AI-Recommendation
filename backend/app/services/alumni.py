"""Alumni pipeline: batch read-model, review -> outcome -> storage split.

Flow (roadmap Sprint 5, redesigned so one real student = one review):
1. bulk_upload/add_documents/remerge_batch (app/services/alumni_intake.py):
   per file — extract text, PASS 1 deterministic PII strip (in memory; the
   raw file/text is never persisted), PASS 2 LLM structured extraction over
   the REDACTED text, then PASS 3 (alumni_merge.py) merges every
   successfully-extracted document's profile into ONE profile. The result
   (chosen values + per-field source document(s) + a conflicting flag) is
   PERSISTED (alumni_batches.ai_merged_profile) — reading a batch
   (list_pending/list_stored/get_batch below) reads that persisted result,
   it does NOT re-run the merge.
2. review (save_review below): staff corrects the pre-filled MERGED profile
   in the Review Modal; text fields are scanned for PII and refused on a hit.
3. outcome (map_outcome below): staff maps the accepted university/course/
   intake. This finalizes: the success story is AI-written from the
   CONFIRMED, ANONYMIZED profile — never from the documents (see
   app/services/alumni_story.py) — then the storage split runs: the full
   row goes to Postgres alumni_profiles (UPDATE if this batch was already
   stored once — an amend — else INSERT); ONLY alumni_id + the story
   embedding go to the Pinecone alumni index (CLAUDE.md: no GPA/IELTS/etc.
   in vector metadata, ever). A failed upsert marks the row
   pinecone_status='orphaned'; a successful one (fresh or amend) marks it
   'synced'.
"""

import json
import logging
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import universities
from app.services.alumni_extraction import ExtractedAlumniProfile
from app.services.alumni_merge import FieldSource, MergedProfile, empty_field_sources
from app.services.alumni_story import build_alumni_story_text, upsert_story_embedding
from app.services.matching_filters import alumnus_meets_current_requirements
from app.services.pii import scan_pii

logger = logging.getLogger(__name__)


class BatchNotFoundError(Exception):
    def __init__(self, batch_id: str) -> None:
        super().__init__(f"alumni batch {batch_id!r} does not exist")


class NotReviewedError(Exception):
    def __init__(self, batch_id: str) -> None:
        super().__init__(
            f"alumni batch {batch_id!r} has no confirmed profile yet — review it first"
        )


class AlreadyStoredError(Exception):
    def __init__(self, batch_id: str, alumni_id: str) -> None:
        super().__init__(f"alumni batch {batch_id!r} is already stored as {alumni_id!r}")


class BatchStillLinkedError(Exception):
    def __init__(self, batch_id: str, alumni_id: str) -> None:
        super().__init__(
            f"alumni batch {batch_id!r} is still linked to profile {alumni_id!r} — "
            "delete that profile first (DELETE /alumni/{alumni_id}), then purge the batch"
        )


class PiiInInputError(Exception):
    def __init__(self, where: str, findings: list[str]) -> None:
        super().__init__(
            f"{where} contains PII-looking content ({len(findings)} finding(s), "
            f"e.g. {findings[:3]}) — remove it before storing"
        )


class MissingRequiredFieldsError(Exception):
    """The data-completeness gate restored for save_review/map_outcome, undoing
    commit 34d98f3 (2026-07-18)'s removal of the Review Modal's required-field
    restriction. reasons are stable identifiers, not prose -- the frontend
    maps them to its own display text so the same missing-field list renders
    identically whether the frontend's live gate caught it, was bypassed, or
    disagrees with the backend."""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = reasons
        super().__init__(f"profile is missing required field(s): {', '.join(reasons)}")


class ConfirmedProfile(ExtractedAlumniProfile):
    """The Review Modal's output. No field is required — alumni_previous_major
    and alumni_cgpa were the last two with a required/non-null override
    (alumni_profiles.alumni_previous_major/alumni_cgpa are now nullable to
    match, see docs/schema.sql); every field can be left empty/null and the
    profile is still saveable. Only the count/boolean fields keep a
    zero/false default (matching the value a form always submits for them),
    not because they're required."""

    alumni_work_experience_years: int = 0
    alumni_publications_count: int = 0
    alumni_moi_accepted: bool = False
    alumni_english_requirement_waived: bool = False
    alumni_got_scholarship: bool = False
    alumni_scholarship_amount: int = 0


class OutcomeRequest(BaseModel):
    master_university_id: str = Field(min_length=1, max_length=50)
    enrolled_course: str = Field(min_length=1, max_length=255)
    intake: str = Field(min_length=1, max_length=50)
    degree_level: str = Field(min_length=1, max_length=50)


class BatchDocumentStatus(BaseModel):
    """One uploaded file's row — always present, whether extraction succeeded or not."""

    upload_id: str
    original_filename: str
    pii_redactions: int
    extraction_error: str | None
    extracted_profile: dict[str, Any] | None  # None iff extraction_error is set
    filename_key_mismatch: bool
    created_at: datetime


class StagedBatch(BaseModel):
    """One batch = one review. merged_profile/field_sources are the
    PERSISTED pass-3 AI merge result (app/services/alumni_merge.py), computed
    once at bulk_upload/add_documents time — reading a batch never re-runs
    it. field_sources has one entry per merged_profile field, always (not
    just conflicting ones): which document(s) it came from, and whether
    same-authority-tier sources genuinely disagreed."""

    batch_id: str
    documents: list[BatchDocumentStatus]
    merged_profile: dict[str, Any]
    field_sources: dict[str, FieldSource]
    merge_error: str | None = None  # set when the pass-3 AI merge call failed;
    # merged_profile/field_sources then reflect the last successful merge (or
    # are empty if it has never succeeded) — see remerge_batch() to retry
    confirmed_profile: dict[str, Any] | None = None
    review_status: str
    alumni_id: str | None = None
    existing_outcome: OutcomeRequest | None = None  # set when amending a stored batch
    alumnus_meets_current_requirements: bool | None = None  # 2026-10: live,
    # on-read check -- does this stored alumnus's OWN stated CGPA/English
    # score still clear the university's CURRENT requirement minimum (it
    # was true when they applied, but the bar can move since). None when
    # alumni_id is None (never stored yet) or nothing is evaluable (same
    # convention as matching_filters.alumnus_meets_current_requirements,
    # which this reuses directly) -- never a hard flag to act on
    # automatically, purely an admin-visible signal.
    has_late_append: bool = False  # a later add_documents call couldn't cross-check
    # its files against documents already in this batch -- see alumni_batches
    # .has_late_append in docs/schema.sql
    created_at: datetime
    stored_at: datetime | None = None  # set once, by the first successful map_outcome,
    # and never cleared afterwards -- the reliable "was this EVER stored" signal,
    # unlike alumni_id (nulled by a profile hard-delete) or review_status (reset by
    # a later add_documents reopen). Frontend: gate any "was this ever stored"
    # decision (e.g. Discard-eligibility) on this, not alumni_id/review_status.
    pinecone_status: str | None = None  # the stored profile's own sync state
    # (synced | orphaned), read from alumni_profiles via alumni_id -- None when
    # alumni_id is None (never stored, or profile since hard-deleted). Retry-sync
    # eligible only when 'orphaned' AND delete_initiated_at is also None below.
    delete_initiated_at: datetime | None = None  # non-NULL = this profile is
    # mid-deletion (see admin_actions.py) -- a retry-sync action must exclude it
    # even though pinecone_status also reads 'orphaned' in that state.
    uploaded_by: str | None = None  # admin_users.user_id of whoever STARTED this
    # batch (bulk_upload/bulk_upload_zip only -- a later add_documents() call
    # never changes it); None for pre-existing batches or a since-deleted account.
    uploaded_by_email: str | None = None  # resolved via admin_users for display;
    # None exactly when uploaded_by is None.


class DiscardedBatch(BaseModel):
    batch_id: str
    documents_deleted: int


class PurgedBatch(BaseModel):
    batch_id: str
    documents_deleted: int


class StoredAlumni(BaseModel):
    alumni_id: str
    batch_id: str
    master_university_id: str
    enrolled_course: str
    intake: str
    degree_level: str
    success_story: str
    embedding_synced: bool  # False = vector upsert failed, row is orphaned for retry


_SELECT_BATCH_STATUS = text("""
    SELECT b.batch_id, b.review_status, b.confirmed_profile, b.filename_key_hash,
           b.has_late_append, b.alumni_id, b.ai_merged_profile, b.ai_merge_error,
           b.created_at, b.reviewed_at, b.stored_at,
           b.uploaded_by, u.email AS uploaded_by_email
    FROM alumni_batches b
    LEFT JOIN admin_users u ON u.user_id = b.uploaded_by
    WHERE b.batch_id = :batch_id
    """)

_SELECT_PENDING_BATCHES = text("""
    SELECT b.batch_id, b.review_status, b.confirmed_profile, b.has_late_append, b.alumni_id,
           b.ai_merged_profile, b.ai_merge_error, b.created_at, b.stored_at,
           b.uploaded_by, u.email AS uploaded_by_email
    FROM alumni_batches b
    LEFT JOIN admin_users u ON u.user_id = b.uploaded_by
    WHERE b.review_status <> 'stored'
    ORDER BY b.created_at, b.batch_id
    """)

_COUNT_BATCH_DOCUMENTS = text("""
    SELECT COUNT(*) FROM alumni_staging WHERE batch_id = :batch_id
    """)

_COUNT_ALUMNI_PROFILES = text("SELECT COUNT(*) FROM alumni_profiles")

# the stored_at IS NULL guard is the real safety net, not just the earlier
# read in discard_batch() -- it also covers the race where outcome() mints
# alumni_id and commits between that read and this delete. alumni_staging
# rows cascade-delete automatically (ON DELETE CASCADE on batch_id).
#
# Deliberately stored_at, not alumni_id: alumni_id alone is NOT a reliable
# "never stored" signal -- a right-to-erasure hard-delete nulls a STORED
# batch's alumni_id too (_UNLINK_ALUMNI_BATCHES), while leaving stored_at
# untouched. stored_at is set exactly once, by _MARK_BATCH_STORED, and
# nothing anywhere ever clears it back to NULL -- it survives both the
# hard-delete unlink and a later add_documents() reopen
# (_REOPEN_BATCH_FOR_REVIEW touches only review_status), so it correctly
# identifies "was this batch EVER stored" regardless of what alumni_id or
# review_status are right now.
_DISCARD_BATCH = text("""
    DELETE FROM alumni_batches WHERE batch_id = :batch_id AND stored_at IS NULL
    RETURNING batch_id
    """)

# Purge: permanent removal for a batch whose profile is already gone
# (alumni_id IS NULL) -- the terminal state discard_batch() can never reach
# (stored_at is always set there). Deliberately no stored_at guard: unlike
# discard_batch(), a purge-eligible batch WAS stored once, that's the whole
# scenario this exists for. alumni_id IS NULL is checked by the caller
# (purge_alumni_batch) before this runs, inside the same transaction, so a
# profile minted between the check and this DELETE can never be silently
# orphaned. alumni_staging rows cascade-delete automatically.
_PURGE_BATCH = text("""
    DELETE FROM alumni_batches WHERE batch_id = :batch_id AND alumni_id IS NULL
    RETURNING batch_id
    """)

_SELECT_STORED_BATCHES = text("""
    SELECT b.batch_id, b.review_status, b.confirmed_profile, b.has_late_append, b.alumni_id,
           b.ai_merged_profile, b.ai_merge_error, b.created_at, b.stored_at,
           b.uploaded_by, u.email AS uploaded_by_email
    FROM alumni_batches b
    LEFT JOIN admin_users u ON u.user_id = b.uploaded_by
    WHERE b.review_status = 'stored'
    ORDER BY b.stored_at DESC
    LIMIT :limit
    """)

_SELECT_DOCS_FOR_BATCH = text("""
    SELECT upload_id, batch_id, original_filename, pii_redactions, extracted_profile,
           extraction_error, filename_key_mismatch, doc_index, created_at
    FROM alumni_staging WHERE batch_id = :batch_id
    ORDER BY doc_index
    """)

_SELECT_PENDING_DOCS = text("""
    SELECT s.upload_id, s.batch_id, s.original_filename, s.pii_redactions,
           s.extracted_profile, s.extraction_error, s.filename_key_mismatch,
           s.doc_index, s.created_at
    FROM alumni_staging s
    JOIN alumni_batches b ON b.batch_id = s.batch_id
    WHERE b.review_status <> 'stored'
    ORDER BY s.batch_id, s.doc_index
    """)

_SELECT_STORED_DOCS = text("""
    SELECT s.upload_id, s.batch_id, s.original_filename, s.pii_redactions,
           s.extracted_profile, s.extraction_error, s.filename_key_mismatch,
           s.doc_index, s.created_at
    FROM alumni_staging s
    JOIN alumni_batches b ON b.batch_id = s.batch_id
    WHERE b.review_status = 'stored'
    ORDER BY s.batch_id, s.doc_index
    """)

_SAVE_REVIEW = text("""
    UPDATE alumni_batches
    SET confirmed_profile = CAST(:confirmed_profile AS JSONB),
        review_status = 'reviewed', reviewed_at = CURRENT_TIMESTAMP
    WHERE batch_id = :batch_id AND review_status <> 'stored'
    RETURNING batch_id
    """)

# 2026-08-16: replaces a bare university_exists() boolean check in
# map_outcome() -- the real name is needed for build_alumni_story_text(),
# not just a yes/no. Real bug this fixes: map_outcome previously never
# fetched the name, so the story text fell back to the raw
# master_university_id (confirmed leaking into 2 of 5 real stories).
_SELECT_UNIVERSITY_NAME_FOR_OUTCOME = text(
    "SELECT university_name FROM university_metadata "
    "WHERE master_university_id = :master_university_id"
)

_SELECT_ALUMNI_OUTCOME = text("""
    SELECT master_university_id, enrolled_course, intake, degree_level
    FROM alumni_profiles WHERE alumni_id = :alumni_id
    """)

_SELECT_ALUMNI_SYNC_STATUS = text("""
    SELECT pinecone_status, delete_initiated_at FROM alumni_profiles WHERE alumni_id = :alumni_id
    """)

# 2026-10: real gap -- a stored alumnus's own stated CGPA/English score was
# true when they applied, but the university's requirements can tighten
# later (scrape+cutover, or a manual admin edit), leaving their story a
# misleading guarantee for today's applicant. Computed fresh on every read
# (never cached/stored) via the SAME pure comparison function the live
# matching pipeline uses (app.services.matching_filters.
# alumnus_meets_current_requirements) -- one join, zero new columns.
_SELECT_ALUMNI_REQUIREMENT_CHECK = text("""
    SELECT ap.alumni_cgpa, ap.alumni_english_test_type, ap.alumni_english_test_score,
           um.min_cgpa_required, um.min_ielts_required, um.min_pte_required
    FROM alumni_profiles ap
    JOIN university_metadata um ON um.master_university_id = ap.master_university_id
    WHERE ap.alumni_id = :alumni_id
    """)

_INSERT_ALUMNI = text("""
    INSERT INTO alumni_profiles (
        alumni_id, master_university_id, enrolled_course, intake, degree_level,
        alumni_previous_major, alumni_previous_degree_level, alumni_cgpa,
        alumni_grade_descriptor,
        alumni_previous_degree_completion_year, alumni_english_test_type,
        alumni_english_test_score, alumni_moi_accepted,
        alumni_english_requirement_waived, alumni_nationality, alumni_current_residence_country,
        alumni_work_experience_years, alumni_publications_count,
        alumni_got_scholarship, alumni_scholarship_amount,
        alumni_original_pref_countries, alumni_visa_rejection_history,
        alumni_preferred_subjects, alumni_preferred_intakes,
        raw_success_story_text
    ) VALUES (
        :alumni_id, :master_university_id, :enrolled_course, :intake, :degree_level,
        :alumni_previous_major, :alumni_previous_degree_level, :alumni_cgpa,
        :alumni_grade_descriptor,
        :alumni_previous_degree_completion_year, :alumni_english_test_type,
        :alumni_english_test_score, :alumni_moi_accepted,
        :alumni_english_requirement_waived, :alumni_nationality, :alumni_current_residence_country,
        :alumni_work_experience_years, :alumni_publications_count,
        :alumni_got_scholarship, :alumni_scholarship_amount,
        CAST(:alumni_original_pref_countries AS TEXT[]),
        CAST(:alumni_visa_rejection_history AS TEXT[]),
        CAST(:alumni_preferred_subjects AS TEXT[]),
        CAST(:alumni_preferred_intakes AS TEXT[]),
        :raw_success_story_text
    )
    """)

_UPDATE_ALUMNI = text("""
    UPDATE alumni_profiles SET
        master_university_id = :master_university_id,
        enrolled_course = :enrolled_course,
        intake = :intake,
        degree_level = :degree_level,
        alumni_previous_major = :alumni_previous_major,
        alumni_previous_degree_level = :alumni_previous_degree_level,
        alumni_cgpa = :alumni_cgpa,
        alumni_grade_descriptor = :alumni_grade_descriptor,
        alumni_previous_degree_completion_year = :alumni_previous_degree_completion_year,
        alumni_english_test_type = :alumni_english_test_type,
        alumni_english_test_score = :alumni_english_test_score,
        alumni_moi_accepted = :alumni_moi_accepted,
        alumni_english_requirement_waived = :alumni_english_requirement_waived,
        alumni_nationality = :alumni_nationality,
        alumni_current_residence_country = :alumni_current_residence_country,
        alumni_work_experience_years = :alumni_work_experience_years,
        alumni_publications_count = :alumni_publications_count,
        alumni_got_scholarship = :alumni_got_scholarship,
        alumni_scholarship_amount = :alumni_scholarship_amount,
        alumni_original_pref_countries = CAST(:alumni_original_pref_countries AS TEXT[]),
        alumni_visa_rejection_history = CAST(:alumni_visa_rejection_history AS TEXT[]),
        alumni_preferred_subjects = CAST(:alumni_preferred_subjects AS TEXT[]),
        alumni_preferred_intakes = CAST(:alumni_preferred_intakes AS TEXT[]),
        raw_success_story_text = :raw_success_story_text
    WHERE alumni_id = :alumni_id
    """)

_MARK_BATCH_STORED = text("""
    UPDATE alumni_batches
    SET review_status = 'stored', alumni_id = :alumni_id, stored_at = CURRENT_TIMESTAMP
    WHERE batch_id = :batch_id
    """)

_MARK_ALUMNI_ORPHANED = text("""
    UPDATE alumni_profiles SET pinecone_status = 'orphaned'
    WHERE alumni_id = :alumni_id
    """)

_MARK_ALUMNI_SYNCED = text("""
    UPDATE alumni_profiles SET pinecone_status = 'synced'
    WHERE alumni_id = :alumni_id
    """)


def _parse_json(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    return json.loads(raw) if isinstance(raw, str) else dict(raw)


def _batch_document_status(row: Any) -> BatchDocumentStatus:
    return BatchDocumentStatus(
        upload_id=row.upload_id,
        original_filename=row.original_filename,
        pii_redactions=row.pii_redactions,
        extraction_error=row.extraction_error,
        extracted_profile=_parse_json(row.extracted_profile),
        filename_key_mismatch=row.filename_key_mismatch,
        created_at=row.created_at,
    )


async def _existing_outcome(engine: AsyncEngine, alumni_id: str | None) -> OutcomeRequest | None:
    """Prefill for the amend flow: the outcome this batch was already stored under."""
    if alumni_id is None:
        return None
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_ALUMNI_OUTCOME, {"alumni_id": alumni_id})).first()
    if row is None:
        return None
    return OutcomeRequest(
        master_university_id=row.master_university_id,
        enrolled_course=row.enrolled_course,
        intake=row.intake,
        degree_level=row.degree_level,
    )


async def _alumni_sync_status(
    engine: AsyncEngine, alumni_id: str | None
) -> tuple[str | None, datetime | None]:
    """(pinecone_status, delete_initiated_at) for the Retry Sync discovery
    badge -- deliberately separate from _existing_outcome/OutcomeRequest
    (a different-purpose model, also reused as a request body elsewhere) so
    this doesn't mix sync-status fields into it."""
    if alumni_id is None:
        return None, None
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_ALUMNI_SYNC_STATUS, {"alumni_id": alumni_id})).first()
    if row is None:
        return None, None
    return row.pinecone_status, row.delete_initiated_at


async def _check_alumnus_meets_current_requirements(
    engine: AsyncEngine, alumni_id: str | None
) -> bool | None:
    """Live, on-read "is this stored alumnus's own evidence still above the
    university's CURRENT bar" check -- see _SELECT_ALUMNI_REQUIREMENT_CHECK's
    own comment. None (not evaluated) when there's no stored profile yet,
    same convention as _alumni_sync_status above."""
    if alumni_id is None:
        return None
    async with engine.connect() as conn:
        row = (
            await conn.execute(_SELECT_ALUMNI_REQUIREMENT_CHECK, {"alumni_id": alumni_id})
        ).first()
    if row is None:
        return None
    return alumnus_meets_current_requirements(
        row.alumni_cgpa,
        row.alumni_english_test_type,
        row.alumni_english_test_score,
        row.min_cgpa_required,
        row.min_ielts_required,
        row.min_pte_required,
    )


async def _build_staged_batch(
    engine: AsyncEngine, batch_row: Any, doc_rows: list[Any]
) -> StagedBatch:
    """Reads the PERSISTED pass-3 AI merge result — does not recompute it.
    ai_merged_profile is NULL when the merge has never succeeded yet (still
    running, or every attempt so far failed); ai_merge_error then surfaces
    why, and merged_profile/field_sources fall back to empty rather than
    ever silently guessing at a merge that hasn't actually happened."""
    documents = [_batch_document_status(r) for r in doc_rows]
    merged_raw = _parse_json(batch_row.ai_merged_profile)
    merged = (
        MergedProfile(**merged_raw)
        if merged_raw is not None
        else MergedProfile(profile=ExtractedAlumniProfile(), field_sources=empty_field_sources())
    )
    existing_outcome = await _existing_outcome(engine, batch_row.alumni_id)
    pinecone_status, delete_initiated_at = await _alumni_sync_status(engine, batch_row.alumni_id)
    meets_current_requirements = await _check_alumnus_meets_current_requirements(
        engine, batch_row.alumni_id
    )
    return StagedBatch(
        batch_id=batch_row.batch_id,
        documents=documents,
        merged_profile=merged.profile.model_dump(),
        field_sources=merged.field_sources,
        merge_error=batch_row.ai_merge_error,
        confirmed_profile=_parse_json(batch_row.confirmed_profile),
        review_status=batch_row.review_status,
        alumni_id=batch_row.alumni_id,
        existing_outcome=existing_outcome,
        alumnus_meets_current_requirements=meets_current_requirements,
        has_late_append=batch_row.has_late_append,
        created_at=batch_row.created_at,
        stored_at=batch_row.stored_at,
        pinecone_status=pinecone_status,
        delete_initiated_at=delete_initiated_at,
        uploaded_by=batch_row.uploaded_by,
        uploaded_by_email=batch_row.uploaded_by_email,
    )


async def _batch_status_row(engine: AsyncEngine, batch_id: str) -> Any:
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_BATCH_STATUS, {"batch_id": batch_id})).first()
    if row is None:
        raise BatchNotFoundError(batch_id)
    return row


async def list_pending(engine: AsyncEngine) -> list[StagedBatch]:
    async with engine.connect() as conn:
        batch_rows = (await conn.execute(_SELECT_PENDING_BATCHES)).all()
        doc_rows = (await conn.execute(_SELECT_PENDING_DOCS)).all()
    docs_by_batch: dict[str, list[Any]] = {}
    for row in doc_rows:
        docs_by_batch.setdefault(row.batch_id, []).append(row)
    return [
        await _build_staged_batch(engine, row, docs_by_batch.get(row.batch_id, []))
        for row in batch_rows
    ]


async def list_stored(engine: AsyncEngine, limit: int = 20) -> list[StagedBatch]:
    async with engine.connect() as conn:
        batch_rows = (await conn.execute(_SELECT_STORED_BATCHES, {"limit": limit})).all()
        doc_rows = (await conn.execute(_SELECT_STORED_DOCS)).all()
    docs_by_batch: dict[str, list[Any]] = {}
    for row in doc_rows:
        docs_by_batch.setdefault(row.batch_id, []).append(row)
    return [
        await _build_staged_batch(engine, row, docs_by_batch.get(row.batch_id, []))
        for row in batch_rows
    ]


class StoredTabCounts(BaseModel):
    stored: int
    deleted: int
    needs_retry: int


class StoredBatchPage(BaseModel):
    items: list[StagedBatch]
    total: int  # rows matching tab + search + uploader filter (the pager's total)
    page: int
    page_size: int
    counts: StoredTabCounts  # tab badges: search-independent, uploader-filter-aware


StoredTab = Literal["stored", "deleted", "needs_retry"]

# Stored batches paged on the server (replaces the old fixed 20-row window
# for the admin page). Tab, search and the uploader filter are all applied in
# SQL. Search covers the same four things the page used to match in the
# browser: batch_id, university name, enrolled course, document filename.
# `%`/`_` in the user's text are escaped by the caller (_like_pattern).
_STORED_PAGE_FROM = """
    FROM alumni_batches b
    LEFT JOIN admin_users u ON u.user_id = b.uploaded_by
    LEFT JOIN alumni_profiles ap ON ap.alumni_id = b.alumni_id
    LEFT JOIN university_metadata um ON um.master_university_id = ap.master_university_id
    WHERE b.review_status = 'stored'
      AND (CAST(:uploader AS TEXT) IS NULL OR u.email = CAST(:uploader AS TEXT))
"""

_STORED_SEARCH_SQL = """
      AND (
        CAST(:pattern AS TEXT) IS NULL
        OR b.batch_id ILIKE CAST(:pattern AS TEXT) ESCAPE '\\'
        OR um.university_name ILIKE CAST(:pattern AS TEXT) ESCAPE '\\'
        OR ap.enrolled_course ILIKE CAST(:pattern AS TEXT) ESCAPE '\\'
        OR EXISTS (
            SELECT 1 FROM alumni_staging s
            WHERE s.batch_id = b.batch_id
              AND s.original_filename ILIKE CAST(:pattern AS TEXT) ESCAPE '\\'
        )
      )
"""

_STORED_TAB_SQL: dict[str, str] = {
    "stored": "",
    "deleted": " AND b.alumni_id IS NULL",
    # same rule as retry_sync.py's eligibility: orphaned, and not mid-deletion
    "needs_retry": " AND ap.pinecone_status = 'orphaned' AND ap.delete_initiated_at IS NULL",
}

_STORED_TAB_COUNTS = text("""
    SELECT COUNT(*) AS stored,
           COUNT(*) FILTER (WHERE b.alumni_id IS NULL) AS deleted,
           COUNT(*) FILTER (
               WHERE ap.pinecone_status = 'orphaned' AND ap.delete_initiated_at IS NULL
           ) AS needs_retry
    """ + _STORED_PAGE_FROM)

_SELECT_DOCS_FOR_BATCHES = text("""
    SELECT upload_id, batch_id, original_filename, pii_redactions, extracted_profile,
           extraction_error, filename_key_mismatch, doc_index, created_at
    FROM alumni_staging WHERE batch_id = ANY(:batch_ids)
    ORDER BY batch_id, doc_index
    """)


def _like_pattern(search: str) -> str | None:
    term = search.strip()
    if not term:
        return None
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def list_stored_page(
    engine: AsyncEngine,
    *,
    page: int,
    page_size: int,
    tab: StoredTab = "stored",
    search: str = "",
    uploaded_by_email: str | None = None,
) -> StoredBatchPage:
    params: dict[str, Any] = {
        "pattern": _like_pattern(search),
        "uploader": uploaded_by_email,
    }
    where = _STORED_PAGE_FROM + _STORED_SEARCH_SQL + _STORED_TAB_SQL[tab]
    page_sql = text("""
        SELECT b.batch_id, b.review_status, b.confirmed_profile, b.has_late_append, b.alumni_id,
               b.ai_merged_profile, b.ai_merge_error, b.created_at, b.stored_at,
               b.uploaded_by, u.email AS uploaded_by_email
        """ + where + " ORDER BY b.stored_at DESC, b.batch_id LIMIT :limit OFFSET :offset")
    total_sql = text("SELECT COUNT(*) " + where)
    # tab badges ignore the search box (like every other page) but follow the
    # "my uploads" filter, same as the old client-side counts did.
    count_params = {"uploader": uploaded_by_email}
    async with engine.connect() as conn:
        total = (await conn.execute(total_sql, params)).scalar_one()
        batch_rows = (
            await conn.execute(
                page_sql, {**params, "limit": page_size, "offset": (page - 1) * page_size}
            )
        ).all()
        counts_row = (await conn.execute(_STORED_TAB_COUNTS, count_params)).one()
        doc_rows = (
            (
                await conn.execute(
                    _SELECT_DOCS_FOR_BATCHES, {"batch_ids": [r.batch_id for r in batch_rows]}
                )
            ).all()
            if batch_rows
            else []
        )
    docs_by_batch: dict[str, list[Any]] = {}
    for row in doc_rows:
        docs_by_batch.setdefault(row.batch_id, []).append(row)
    items = [
        await _build_staged_batch(engine, row, docs_by_batch.get(row.batch_id, []))
        for row in batch_rows
    ]
    return StoredBatchPage(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        counts=StoredTabCounts(
            stored=counts_row.stored,
            deleted=counts_row.deleted,
            needs_retry=counts_row.needs_retry,
        ),
    )


async def count_profiles(engine: AsyncEngine) -> int:
    """Total real, stored alumni (alumni_profiles rows) -- unlike
    list_stored's 20-row "recently stored" window, this is the actual total,
    for callers that need a real count rather than a browsable list (e.g.
    the sidebar nav badge)."""
    async with engine.connect() as conn:
        return (await conn.execute(_COUNT_ALUMNI_PROFILES)).scalar_one()


async def get_batch(engine: AsyncEngine, batch_id: str) -> StagedBatch:
    batch_row = await _batch_status_row(engine, batch_id)
    async with engine.connect() as conn:
        doc_rows = (await conn.execute(_SELECT_DOCS_FOR_BATCH, {"batch_id": batch_id})).all()
    return await _build_staged_batch(engine, batch_row, doc_rows)


async def discard_batch(engine: AsyncEngine, batch_id: str) -> DiscardedBatch:
    """Hard-delete a batch that has NEVER been mapped to an outcome — gated
    on stored_at, not alumni_id. stored_at is set exactly once, by
    map_outcome() minting alumni_id and upserting the story embedding, and
    nothing ever clears it back to NULL afterwards; an eligible (never-
    stored) batch has stored_at NULL, so there is categorically no vector
    id to check for. alumni_id alone would NOT be a safe guard here: a
    right-to-erasure hard-delete nulls a STORED batch's alumni_id too
    (_UNLINK_ALUMNI_BATCHES) while leaving stored_at untouched, and a later
    add_documents() call can reopen that same batch back to
    review_status='pending_review' (_REOPEN_BATCH_FOR_REVIEW touches only
    review_status) — at that point alumni_id IS NULL and review_status
    IS NOT 'stored', making it indistinguishable from a genuinely
    never-stored batch by either of those two fields alone, even though it
    has real prior history (a completed store, and a Pinecone vector that
    already existed and was already cleaned up by the profile delete). The
    real safety net is the atomic 'stored_at IS NULL' guard on
    _DISCARD_BATCH itself, which also catches the race where outcome()
    commits between the read below and the delete. Blocked
    (AlreadyStoredError) for any batch that has ever been stored, however
    it got reopened since. alumni_staging rows cascade-delete
    automatically."""
    row = await _batch_status_row(engine, batch_id)
    if row.stored_at is not None:
        raise AlreadyStoredError(batch_id, row.alumni_id or "unknown")

    async with engine.begin() as conn:
        doc_count = (
            await conn.execute(_COUNT_BATCH_DOCUMENTS, {"batch_id": batch_id})
        ).scalar_one()
        deleted = (await conn.execute(_DISCARD_BATCH, {"batch_id": batch_id})).first()
    if deleted is None:
        fresh = await _batch_status_row(engine, batch_id)
        raise AlreadyStoredError(batch_id, fresh.alumni_id or "unknown")

    return DiscardedBatch(batch_id=batch_id, documents_deleted=doc_count)


async def purge_alumni_batch(engine: AsyncEngine, batch_id: str) -> PurgedBatch:
    """Permanent removal for a batch stuck in the one terminal state
    discard_batch() can never reach: stored, then its profile hard-deleted
    (alumni_id NULL, but stored_at still set forever -- see discard_batch's
    own docstring for why that combination permanently blocks it there).

    Without this, the only way to leave that state was Add files -> Review,
    which reopens the SAME batch_id and re-merges from EVERY alumni_staging
    row ever attached to it (app.services.alumni_intake._run_and_persist_
    merge selects the full set, not just newly-added files) -- resurrecting
    documents that predate the profile deletion into the new outcome. This
    action gives a genuine way out that doesn't do that: delete the batch
    (and its now-orphaned staging rows, cascade) outright.

    Blocked (BatchStillLinkedError) while alumni_id is still set -- the
    profile must be deleted first (DELETE /alumni/{alumni_id}), same
    dependency order _UNLINK_ALUMNI_BATCHES already establishes elsewhere.
    """
    row = await _batch_status_row(engine, batch_id)
    if row.alumni_id is not None:
        raise BatchStillLinkedError(batch_id, row.alumni_id)

    async with engine.begin() as conn:
        doc_count = (
            await conn.execute(_COUNT_BATCH_DOCUMENTS, {"batch_id": batch_id})
        ).scalar_one()
        deleted = (await conn.execute(_PURGE_BATCH, {"batch_id": batch_id})).first()
    if deleted is None:
        fresh = await _batch_status_row(engine, batch_id)
        raise BatchStillLinkedError(batch_id, fresh.alumni_id or "unknown")

    return PurgedBatch(batch_id=batch_id, documents_deleted=doc_count)


def _missing_required_fields(profile: ConfirmedProfile) -> list[str]:
    """The data-completeness gate's rules (see MissingRequiredFieldsError):
    previous_major and previous_degree_level are each independently
    required; cgpa/grade_descriptor and nationality/current_residence_country
    are each required as an either-or pair, since a document commonly states
    only one side of either pair. Never fills/guesses a value -- only
    reports which requirement(s), if any, are unmet."""
    reasons: list[str] = []
    if not profile.alumni_previous_major:
        reasons.append("previous_major")
    if not profile.alumni_previous_degree_level:
        reasons.append("previous_degree_level")
    if profile.alumni_cgpa is None and not profile.alumni_grade_descriptor:
        reasons.append("cgpa_or_grade_descriptor")
    if not profile.alumni_nationality and not profile.alumni_current_residence_country:
        reasons.append("nationality_or_residence_country")
    return reasons


async def save_review(engine: AsyncEngine, batch_id: str, profile: ConfirmedProfile) -> StagedBatch:
    """Store the staff-confirmed profile. Blocked by the required-field gate
    (see MissingRequiredFieldsError) before anything else runs. Free-text
    fields must also be PII-clean; alumni_previous_major is guaranteed
    present past the gate, so it's always safe to join into the PII scan."""
    missing = _missing_required_fields(profile)
    if missing:
        raise MissingRequiredFieldsError(missing)

    text_fields = " ".join(
        [
            *([profile.alumni_previous_major] if profile.alumni_previous_major else []),
            *profile.alumni_original_pref_countries,
            *profile.alumni_visa_rejection_history,
            *profile.alumni_preferred_subjects,
            *profile.alumni_preferred_intakes,
        ]
    )
    findings = scan_pii(text_fields)
    if findings:
        raise PiiInInputError("the confirmed profile", findings)

    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _SAVE_REVIEW,
                {"batch_id": batch_id, "confirmed_profile": profile.model_dump_json()},
            )
        ).first()
    if row is None:
        raise BatchNotFoundError(batch_id)
    return await get_batch(engine, batch_id)


async def map_outcome(
    engine: AsyncEngine, settings: Settings, batch_id: str, outcome: OutcomeRequest
) -> StoredAlumni:
    """Finalize: story from the confirmed profile, then the storage split.

    If this batch already has an alumni_id (a document was added after it was
    first stored, reopening it for review), this AMENDS the existing
    alumni_profiles row and re-upserts the SAME Pinecone vector id instead of
    inserting a duplicate."""
    batch = await get_batch(engine, batch_id)
    if batch.review_status == "stored" and batch.alumni_id:
        raise AlreadyStoredError(batch_id, batch.alumni_id)
    if batch.confirmed_profile is None:
        raise NotReviewedError(batch_id)
    async with engine.connect() as conn:
        university_row = (
            await conn.execute(
                _SELECT_UNIVERSITY_NAME_FOR_OUTCOME,
                {"master_university_id": outcome.master_university_id},
            )
        ).first()
    if university_row is None:
        raise universities.UniversityNotFoundError(outcome.master_university_id)

    profile = ConfirmedProfile(**batch.confirmed_profile)
    # re-checked here, not just in save_review: a batch reviewed before this
    # gate existed can have a confirmed_profile already persisted incomplete
    missing = _missing_required_fields(profile)
    if missing:
        raise MissingRequiredFieldsError(missing)
    story = build_alumni_story_text(profile, outcome, university_row.university_name)
    # enrolled_course/intake are raw admin-typed free text, never
    # independently PII-scanned before reaching the story (unlike every
    # ConfirmedProfile field, already scanned in save_review) -- this is
    # the same defensive scan the old LLM-generated story always ran on
    # its own output, kept here now that the story is built from
    # already-scanned fields plus these two unscanned ones.
    findings = scan_pii(story)
    if findings:
        raise PiiInInputError("the generated story", findings)

    is_amend = batch.alumni_id is not None
    alumni_id = batch.alumni_id if is_amend else f"alm-{uuid4().hex[:12]}"
    params = (
        profile.model_dump()
        | outcome.model_dump()
        | {"alumni_id": alumni_id, "raw_success_story_text": story}
    )
    async with engine.begin() as conn:
        await conn.execute(_UPDATE_ALUMNI if is_amend else _INSERT_ALUMNI, params)
        await conn.execute(_MARK_BATCH_STORED, {"batch_id": batch_id, "alumni_id": alumni_id})

    embedding_synced = True
    try:
        await upsert_story_embedding(settings, alumni_id, story)
    except Exception:  # the profile row survives; the vector is retried later
        embedding_synced = False
        async with engine.begin() as conn:
            await conn.execute(_MARK_ALUMNI_ORPHANED, {"alumni_id": alumni_id})
    else:
        async with engine.begin() as conn:
            await conn.execute(_MARK_ALUMNI_SYNCED, {"alumni_id": alumni_id})

    return StoredAlumni(
        alumni_id=alumni_id,
        batch_id=batch_id,
        master_university_id=outcome.master_university_id,
        enrolled_course=outcome.enrolled_course,
        intake=outcome.intake,
        degree_level=outcome.degree_level,
        success_story=story,
        embedding_synced=embedding_synced,
    )
