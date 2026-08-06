"""Alumni pipeline: bulk upload -> review -> outcome -> storage split.

Flow (roadmap Sprint 5, redesigned so one real student = one review):
1. bulk_upload: one call mints ONE batch_id; per file — extract text, PASS 1
   deterministic PII strip (in memory; the raw file/text is never
   persisted), PASS 2 LLM structured extraction over the REDACTED text.
   EVERY file gets a staging row, success or failure — nothing silently
   disappears.
2. PASS 3 (app/services/alumni_merge.py) runs ONCE, right after every
   document in this call finishes Pass 2 — an AI call that merges every
   successfully-extracted document's profile into ONE profile, weighing
   certificates/transcripts as authoritative for the degree-fact bundle and
   SOPs/CVs/recommendation letters as supplementary. The result (chosen
   values + per-field source document(s) + a conflicting flag) is PERSISTED
   (alumni_batches.ai_merged_profile) — reading a batch (list_pending/
   list_stored/get_batch) reads that persisted result, it does NOT re-run
   the merge. A merge failure (rate limit, provider error) is persisted as
   ai_merge_error instead of losing the whole bulk_upload/add_documents
   call; the batch still appears in review with a visible error and can be
   retried via remerge_batch().
3. review: staff corrects the pre-filled MERGED profile in the Review Modal;
   text fields are scanned for PII and refused on a hit.
4. add_documents: a batch accepts more files at ANY review_status, including
   'stored' — appending to an already-reviewed/stored batch reopens it to
   'pending_review' WITHOUT clearing confirmed_profile/alumni_id, so a
   document discovered late amends the existing record instead of
   duplicating it. The merge (step 2) reruns and re-persists over the FULL
   document set, not just the newly added files.
5. outcome: staff maps the accepted university/course/intake. This finalizes:
   the success story is AI-written from the CONFIRMED, ANONYMIZED profile —
   never from the documents — then the storage split runs: the full row goes
   to Postgres alumni_profiles (UPDATE if this batch was already stored
   once — an amend — else INSERT); ONLY alumni_id + the story embedding go to
   the Pinecone alumni index (CLAUDE.md: no GPA/IELTS/etc. in vector
   metadata, ever). A failed upsert marks the row pinecone_status='orphaned';
   a successful one (fresh or amend) marks it 'synced'.
"""

import asyncio
import hashlib
import json
import logging
from datetime import datetime
from typing import Any
from uuid import uuid4

from pinecone import Pinecone
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import universities
from app.services.alumni_extraction import (
    DocumentExtraction,
    ExtractedAlumniProfile,
    extract_document_text,
    extract_profile,
)
from app.services.alumni_merge import (
    DocumentProfile,
    FieldSource,
    MergedProfile,
    merge_documents,
)
from app.services.llm import LLMRateLimitError, StructuredLLM, get_structured_llm
from app.services.ocr import get_pdf_ocr
from app.services.pii import (
    MAX_NAME_DETECTION_CHARS,
    dedupe_names,
    detect_names,
    detect_names_llm,
    extract_email_key,
    redact_filename,
    redact_pii,
    scan_pii,
)

logger = logging.getLogger(__name__)

MAX_DOCUMENT_BYTES = 15 * 1024 * 1024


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


class StoryGenerationError(Exception):
    """The success-story LLM call failed after retries; retry the outcome call."""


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
    has_late_append: bool = False  # a later add_documents call couldn't cross-check
    # its files against documents already in this batch -- see alumni_batches
    # .has_late_append in docs/schema.sql
    created_at: datetime
    stored_at: datetime | None = None  # set once, by the first successful map_outcome,
    # and never cleared afterwards -- the reliable "was this EVER stored" signal,
    # unlike alumni_id (nulled by a profile hard-delete) or review_status (reset by
    # a later add_documents reopen). Frontend: gate any "was this ever stored"
    # decision (e.g. Discard-eligibility) on this, not alumni_id/review_status.


class BulkUploadResult(BaseModel):
    batch_id: str
    documents: list[BatchDocumentStatus]


class DiscardedBatch(BaseModel):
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


class GeneratedStory(BaseModel):
    story: str = Field(description="A short anonymized success-story narrative")


STORY_SYSTEM_PROMPT = """\
You write a short, anonymized success story (120-180 words) about a student
who was accepted to study abroad, from a structured profile. It will be
embedded for similarity search against future applicants.

Rules:
- NEVER invent or include a name, email, phone number, or any identifier —
  refer to the person only as "the student".
- Mention the concrete facts that make the precedent useful: previous major,
  CGPA, English proficiency (an IELTS/PTE/TOEFL score, MOI acceptance, or a
  waived requirement), nationality, work experience, scholarship,
  visa-rejection history, and the accepted university, course and intake.
- State nationality as a plain factual detail, in the same neutral tone as
  the accepted university or course — e.g. "a Bangladeshi student accepted
  into...". NEVER frame it as a challenge, obstacle, or barrier the student
  overcame; it is descriptive context, not a narrative device.
- Plain factual tone; no marketing language."""


_INSERT_BATCH = text("INSERT INTO alumni_batches (batch_id) VALUES (:batch_id)")

_SELECT_BATCH_STATUS = text("""
    SELECT batch_id, review_status, confirmed_profile, filename_key_hash,
           has_late_append, alumni_id, ai_merged_profile, ai_merge_error,
           created_at, reviewed_at, stored_at
    FROM alumni_batches WHERE batch_id = :batch_id
    """)

_SELECT_PENDING_BATCHES = text("""
    SELECT batch_id, review_status, confirmed_profile, has_late_append, alumni_id,
           ai_merged_profile, ai_merge_error, created_at, stored_at
    FROM alumni_batches
    WHERE review_status <> 'stored'
    ORDER BY created_at, batch_id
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

_SELECT_STORED_BATCHES = text("""
    SELECT batch_id, review_status, confirmed_profile, has_late_append, alumni_id,
           ai_merged_profile, ai_merge_error, created_at, stored_at
    FROM alumni_batches
    WHERE review_status = 'stored'
    ORDER BY stored_at DESC
    LIMIT :limit
    """)

_SAVE_MERGE = text("""
    UPDATE alumni_batches
    SET ai_merged_profile = CAST(:ai_merged_profile AS JSONB), ai_merge_error = NULL
    WHERE batch_id = :batch_id
    """)

_SAVE_MERGE_ERROR = text("""
    UPDATE alumni_batches SET ai_merge_error = :ai_merge_error WHERE batch_id = :batch_id
    """)

_SET_BATCH_FILENAME_KEY_HASH = text("""
    UPDATE alumni_batches SET filename_key_hash = :filename_key_hash
    WHERE batch_id = :batch_id
    """)

_REOPEN_BATCH_FOR_REVIEW = text("""
    UPDATE alumni_batches SET review_status = 'pending_review'
    WHERE batch_id = :batch_id AND review_status <> 'pending_review'
    """)

_MARK_BATCH_HAS_LATE_APPEND = text("""
    UPDATE alumni_batches SET has_late_append = TRUE WHERE batch_id = :batch_id
    """)

_SELECT_NEXT_DOC_INDEX = text("""
    SELECT COALESCE(MAX(doc_index), -1) + 1 AS next_index
    FROM alumni_staging WHERE batch_id = :batch_id
    """)

_INSERT_STAGING = text("""
    INSERT INTO alumni_staging
        (upload_id, batch_id, doc_index, original_filename, filename_key_mismatch,
         redacted_text, pii_redactions, extracted_profile, extraction_error)
    VALUES
        (:upload_id, :batch_id, :doc_index, :original_filename, :filename_key_mismatch,
         :redacted_text, :pii_redactions, CAST(:extracted_profile AS JSONB), :extraction_error)
    RETURNING created_at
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

_SELECT_ALUMNI_OUTCOME = text("""
    SELECT master_university_id, enrolled_course, intake, degree_level
    FROM alumni_profiles WHERE alumni_id = :alumni_id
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


_EMPTY_FIELD_SOURCES: dict[str, FieldSource] = {
    field: FieldSource()
    for field in (
        "alumni_previous_major",
        "alumni_previous_degree_level",
        "alumni_cgpa",
        "alumni_grade_descriptor",
        "alumni_previous_degree_completion_year",
        "alumni_english_test_type",
        "alumni_english_test_score",
        "alumni_moi_accepted",
        "alumni_work_experience_years",
        "alumni_publications_count",
        "alumni_got_scholarship",
        "alumni_scholarship_amount",
        "alumni_original_pref_countries",
        "alumni_visa_rejection_history",
        "alumni_preferred_subjects",
        "alumni_preferred_intakes",
    )
}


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
        else MergedProfile(profile=ExtractedAlumniProfile(), field_sources=_EMPTY_FIELD_SOURCES)
    )
    existing_outcome = await _existing_outcome(engine, batch_row.alumni_id)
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
        has_late_append=batch_row.has_late_append,
        created_at=batch_row.created_at,
        stored_at=batch_row.stored_at,
    )


async def _run_and_persist_merge(engine: AsyncEngine, settings: Settings, batch_id: str) -> None:
    """Pass 3: run the AI merge over every successfully-extracted document in
    this batch (the full set, not just newly-added files) and persist the
    result. Never raises — a merge failure (rate limit, provider error, or a
    missing LLM key) is persisted as ai_merge_error so the batch still
    appears in review with a visible error and a retry action (see
    remerge_batch), instead of losing the whole bulk_upload/add_documents
    call over a transient LLM problem."""
    async with engine.connect() as conn:
        doc_rows = (await conn.execute(_SELECT_DOCS_FOR_BATCH, {"batch_id": batch_id})).all()
    succeeded = [
        DocumentProfile(
            upload_id=r.upload_id,
            original_filename=r.original_filename,
            profile=DocumentExtraction(**(_parse_json(r.extracted_profile) or {})),
        )
        for r in doc_rows
        if r.extraction_error is None and r.extracted_profile is not None
    ]
    try:
        llm = get_structured_llm(settings)
        merged = await merge_documents(llm, succeeded)
    except Exception as exc:
        async with engine.begin() as conn:
            await conn.execute(
                _SAVE_MERGE_ERROR, {"batch_id": batch_id, "ai_merge_error": str(exc)}
            )
        return

    async with engine.begin() as conn:
        await conn.execute(
            _SAVE_MERGE, {"batch_id": batch_id, "ai_merged_profile": merged.model_dump_json()}
        )


async def _batch_status_row(engine: AsyncEngine, batch_id: str) -> Any:
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_BATCH_STATUS, {"batch_id": batch_id})).first()
    if row is None:
        raise BatchNotFoundError(batch_id)
    return row


async def _stage_documents(
    engine: AsyncEngine,
    settings: Settings,
    batch_id: str,
    files: list[tuple[str, bytes]],
    start_index: int,
    filename_key_hash: str | None,
) -> tuple[list[BatchDocumentStatus], str | None]:
    """Three stages for this call's files. EVERY outcome — oversized,
    unsupported type, text-extraction failure, LLM failure, or success —
    produces exactly one row; nothing is silently dropped. Returns the
    staged documents and the batch's filename_key_hash after this call
    (established by the first file with a detectable email in its
    filename, if any).

    Stage 1 extracts raw text for every file in this call (falling back to
    local Tesseract OCR — app/services/ocr.py — for a PDF that extracts
    to empty/near-empty text, the proven signature of a scanned image with
    no embedded text layer), without redacting any of them yet. Stage 2
    collects every name detect_names() (regex, free, instant) finds in each
    file, PLUS an LLM supplement (detect_names_llm(), pii.py) per file for
    phrasing regex's four anchored patterns don't cover — the confirmed
    real-world gap: a reference letter phrased "this letter refers to X
    employment..." states the name in a sentence shape none of
    header/relation-pair/signature/certificate anchors on. Both detectors'
    results go into one shared list across ALL files in this call — this is
    what catches a name that's anchored (or LLM-detected) in one document
    but only appears unanchored, mid-paragraph, in a sibling document (a
    recommendation letter that opens "To Whom It May Concern," and never
    states the applicant's name as its own header, while the CV in the same
    call does). An LLM detection failure for one file (rate limit, timeout,
    provider error) is logged and that file falls back to regex-only
    detection — it never aborts staging for the rest of the call. Stage 3 —
    PASS 1 of the pipeline proper — then redacts each document against its
    own signals PLUS that shared list, before PASS 2's LLM call sees
    anything. Raw text for every file is held in memory only until stage 3
    finishes; nothing raw is ever persisted.

    Scope note: sharing is limited to files processed together in this ONE
    call. A name first established by a document added in a LATER
    add_documents() call is not retroactively applied to documents already
    redacted and stored in an earlier call — their raw text no longer
    exists to re-redact, and persisting the shared name list itself across
    calls would mean storing raw PII in a new column, which defeats the
    point of this module."""
    # ── stage 1: extract raw text for every file; nothing redacted yet ──
    pdf_ocr = get_pdf_ocr(settings)  # None -> a scanned PDF fails loudly, not silently
    raw_texts: list[str | None] = []
    text_extraction_errors: list[str | None] = []
    for filename, data in files:
        if len(data) > MAX_DOCUMENT_BYTES:
            raw_texts.append(None)
            text_extraction_errors.append(
                f"file is {len(data)} bytes; the limit is {MAX_DOCUMENT_BYTES}"
            )
            continue
        try:
            raw_texts.append(
                await asyncio.to_thread(extract_document_text, filename, data, pdf_ocr)
            )
            text_extraction_errors.append(None)
        except Exception as exc:
            raw_texts.append(None)
            text_extraction_errors.append(str(exc))

    # ── stage 2: every name detectable ANYWHERE in this call's files,
    # collected BEFORE redacting any single one of them. Regex first (free,
    # instant), then an LLM supplement per file for phrasing regex's four
    # anchored patterns don't cover -- see detect_names_llm()'s docstring ──
    llm = get_structured_llm(settings)
    detected_names: list[str] = []
    for (filename, _data), raw_text in zip(files, raw_texts, strict=True):
        if raw_text is None:
            continue
        detected_names.extend(detect_names(raw_text))
        if len(raw_text) > MAX_NAME_DETECTION_CHARS:
            logger.warning(
                "raw text for %r in batch %r is %d chars, truncated to %d before LLM "
                "name detection; a name stated only past the cutoff will not be caught "
                "by this pass",
                filename,
                batch_id,
                len(raw_text),
                MAX_NAME_DETECTION_CHARS,
            )
        try:
            detected_names.extend(await detect_names_llm(llm, raw_text))
        except Exception as exc:
            logger.warning(
                "LLM name detection failed for %r in batch %r; falling back to "
                "regex-only detection for this document: %s",
                filename,
                batch_id,
                exc,
            )
    shared_names = dedupe_names(detected_names)

    # ── stage 3: redact each document against its own signals + the shared
    # list, then PASS 2 structured extraction, then insert its row ──
    documents: list[BatchDocumentStatus] = []
    for offset, ((filename, _data), raw_text, text_error) in enumerate(
        zip(files, raw_texts, text_extraction_errors, strict=True)
    ):
        upload_id = f"upl-{uuid4().hex[:12]}"
        redacted_text: str | None = None
        pii_redactions = 0
        extracted: DocumentExtraction | None = None
        extraction_error = text_error

        if raw_text is not None:
            # PASS 1 — deterministic PII strip, before the LLM sees anything.
            # Only the redacted text survives past this line.
            redaction = redact_pii(raw_text, extra_names=shared_names)
            redacted_text, pii_redactions = redaction.text, redaction.redactions
            # PASS 2 — structured extraction over the redacted text. A
            # failure is recorded on the row; review can proceed from a
            # blank/partial merge.
            try:
                extracted = await extract_profile(llm, redacted_text)
            except LLMRateLimitError as exc:
                extraction_error = str(exc)

        key = extract_email_key(filename)
        mismatch = False
        if key is not None:
            key_hash = hashlib.sha256(key.encode()).hexdigest()
            if filename_key_hash is None:
                filename_key_hash = key_hash
            elif key_hash != filename_key_hash:
                mismatch = True

        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    _INSERT_STAGING,
                    {
                        "upload_id": upload_id,
                        "batch_id": batch_id,
                        "doc_index": start_index + offset,
                        "original_filename": redact_filename(filename),
                        "filename_key_mismatch": mismatch,
                        "redacted_text": redacted_text,
                        "pii_redactions": pii_redactions,
                        "extracted_profile": extracted.model_dump_json() if extracted else None,
                        "extraction_error": extraction_error,
                    },
                )
            ).one()
        documents.append(
            BatchDocumentStatus(
                upload_id=upload_id,
                original_filename=redact_filename(filename),
                pii_redactions=pii_redactions,
                extraction_error=extraction_error,
                extracted_profile=extracted.model_dump() if extracted else None,
                filename_key_mismatch=mismatch,
                created_at=row.created_at,
            )
        )
    del raw_texts  # raw text is never persisted -- drop it once every document is redacted
    return documents, filename_key_hash


async def bulk_upload(
    engine: AsyncEngine, settings: Settings, files: list[tuple[str, bytes]]
) -> BulkUploadResult:
    """One call = one new batch (one review per real student)."""
    batch_id = f"bat-{uuid4().hex[:12]}"
    async with engine.begin() as conn:
        await conn.execute(_INSERT_BATCH, {"batch_id": batch_id})
    documents, filename_key_hash = await _stage_documents(
        engine, settings, batch_id, files, start_index=0, filename_key_hash=None
    )
    if filename_key_hash is not None:
        async with engine.begin() as conn:
            await conn.execute(
                _SET_BATCH_FILENAME_KEY_HASH,
                {"batch_id": batch_id, "filename_key_hash": filename_key_hash},
            )
    await _run_and_persist_merge(engine, settings, batch_id)
    return BulkUploadResult(batch_id=batch_id, documents=documents)


async def add_documents(
    engine: AsyncEngine, settings: Settings, batch_id: str, files: list[tuple[str, bytes]]
) -> StagedBatch:
    """Append late files to a batch at ANY review stage. Reopens a
    reviewed/stored batch to 'pending_review' without touching
    confirmed_profile/alumni_id, so a document discovered after storage
    amends the existing record on the next outcome call instead of
    duplicating it.

    If the batch already had documents before this call, the new files
    were NOT cross-checked against them for name redaction — detect_names()
    sharing only runs across files processed together in one call, and raw
    text from the earlier call no longer exists to re-scan. Flag this
    permanently on the batch (has_late_append) so the Review Modal can warn
    staff to double-check the newly added document(s) by hand."""
    status_row = await _batch_status_row(engine, batch_id)
    if status_row.review_status != "pending_review":
        async with engine.begin() as conn:
            await conn.execute(_REOPEN_BATCH_FOR_REVIEW, {"batch_id": batch_id})

    async with engine.connect() as conn:
        next_index = (
            (await conn.execute(_SELECT_NEXT_DOC_INDEX, {"batch_id": batch_id})).one().next_index
        )

    if next_index > 0:
        async with engine.begin() as conn:
            await conn.execute(_MARK_BATCH_HAS_LATE_APPEND, {"batch_id": batch_id})

    _, filename_key_hash = await _stage_documents(
        engine,
        settings,
        batch_id,
        files,
        start_index=next_index,
        filename_key_hash=status_row.filename_key_hash,
    )
    if filename_key_hash != status_row.filename_key_hash:
        async with engine.begin() as conn:
            await conn.execute(
                _SET_BATCH_FILENAME_KEY_HASH,
                {"batch_id": batch_id, "filename_key_hash": filename_key_hash},
            )
    await _run_and_persist_merge(engine, settings, batch_id)
    return await get_batch(engine, batch_id)


async def remerge_batch(engine: AsyncEngine, settings: Settings, batch_id: str) -> StagedBatch:
    """Explicit retry for a batch whose automatic merge (bulk_upload/
    add_documents) failed and left merge_error set — re-runs and re-persists
    pass 3 over the batch's current document set."""
    await _batch_status_row(engine, batch_id)  # raises BatchNotFoundError if missing
    await _run_and_persist_merge(engine, settings, batch_id)
    return await get_batch(engine, batch_id)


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


def _story_user_prompt(profile: ConfirmedProfile, outcome: OutcomeRequest) -> str:
    """The story input is ONLY the confirmed profile + outcome — never documents."""
    return (
        "Confirmed anonymized profile:\n"
        f"{profile.model_dump_json(indent=2)}\n\n"
        "Accepted outcome:\n"
        f"{outcome.model_dump_json(indent=2)}"
    )


async def generate_success_story(
    llm: StructuredLLM, profile: ConfirmedProfile, outcome: OutcomeRequest
) -> str:
    try:
        result = await llm.generate_structured(
            system=STORY_SYSTEM_PROMPT,
            user=_story_user_prompt(profile, outcome),
            schema=GeneratedStory,
        )
    except LLMRateLimitError as exc:
        raise StoryGenerationError(
            f"story generation is rate-limited ({exc}) — retry the outcome call shortly"
        ) from exc
    story = result.story.strip()
    findings = scan_pii(story)
    if findings:
        # the exit guard: a story with PII-looking content is never stored
        raise PiiInInputError("the generated story", findings)
    return story


def _upsert_story_embedding_sync(settings: Settings, alumni_id: str, story: str) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    embeddings = pinecone.inference.embed(
        model=settings.pinecone_embed_model,
        inputs=[story],
        parameters={"input_type": "passage", "truncate": "END"},
    )
    pinecone.Index(settings.pinecone_alumni_index).upsert(
        vectors=[
            {
                "id": alumni_id,
                "values": embeddings[0].values,
                # the storage split, enforced: ONLY alumni_id in metadata.
                # GPA/IELTS/etc. live in Postgres alone (CLAUDE.md).
                "metadata": {"alumni_id": alumni_id},
            }
        ]
    )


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
    if not await universities.university_exists(engine, outcome.master_university_id):
        raise universities.UniversityNotFoundError(outcome.master_university_id)

    profile = ConfirmedProfile(**batch.confirmed_profile)
    # re-checked here, not just in save_review: a batch reviewed before this
    # gate existed can have a confirmed_profile already persisted incomplete
    missing = _missing_required_fields(profile)
    if missing:
        raise MissingRequiredFieldsError(missing)
    llm = get_structured_llm(settings)
    story = await generate_success_story(llm, profile, outcome)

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
        await asyncio.to_thread(_upsert_story_embedding_sync, settings, alumni_id, story)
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
