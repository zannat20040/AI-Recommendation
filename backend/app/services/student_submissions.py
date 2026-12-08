"""Student document-upload pipeline, Phase 1 (roadmap.md Sprint 6 widget
"upload documents" path -- see this session's design-report notes,
docs/roadmap.md Sprint 6/9.8).

Reuses the alumni pipeline's Pass 2 (extract_profile) and Pass 3
(merge_documents) AS-IS, adapted for a synchronous single-submission flow:
no staff-review batch/state-machine, no async retry -- extraction+merge
happens in one request, then Stage 1 classification (classify_profile,
unchanged) runs on the assembled profile.

Phase 2 (AI-grounded university recommendations,
student_submission_recommendations) is NOT implemented here -- this
module always leaves that table empty; nothing here computes
ai_reasoning/ai_model_used either.

Data is ALWAYS persisted regardless of consent or classification outcome
(explicit decision). Raw documents ARE kept, unlike the
alumni pipeline's "never store raw documents" policy: this is a live
student's own materials for counsellor review, not a stripped-forever
third-party historical record.
"""

import asyncio
import logging
import mimetypes
import time
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, EmailStr, Field, field_validator
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.alumni_extraction import (
    EnglishTestSchema,
    ExtractedAlumniProfile,
    extract_profile,
)
from app.services.alumni_merge import DocumentProfile, MergedProfile, merge_documents
from app.services.document_text import extract_document_text
from app.services.file_storage import get_file_storage, upload_file
from app.services.llm import LLMRateLimitError, get_structured_llm
from app.services.ocr import get_pdf_ocr
from app.services.pii import dedupe_names, detect_names, redact_pii
from app.services.widget import (
    CgpaScale,
    StudentProfilePayload,
    WidgetSubmissionResponse,
    WorkExperienceSchema,
    classify_profile,
    validate_phone_format,
)

logger = logging.getLogger(__name__)

# Cap on the TOTAL size of everything one student uploads in a single go (not
# per file), matching the "up to 25 MB in total" the widget's upload step
# tells the student. Deliberately its own constant, not
# alumni_intake.MAX_DOCUMENT_BYTES (15 MB per file, the admin alumni upload's
# cap).
STUDENT_MAX_TOTAL_UPLOAD_BYTES = 25 * 1024 * 1024
STUDENT_MAX_FILES = 20  # each file costs its own OCR and AI calls

# How many of ONE upload's documents are read (OCR / LLM extraction) at once.
# It only bounds in-flight work per request; the Gemini calls themselves are
# still paced by llm_rate_limiter's shared per-minute budget.
DOCUMENT_CONCURRENCY = 4


class NoDocumentsError(Exception):
    def __init__(self) -> None:
        super().__init__("at least one document must be uploaded")


class UploadTooLargeError(Exception):
    def __init__(self, total_bytes: int) -> None:
        super().__init__(
            f"your files add up to {total_bytes / (1024 * 1024):.1f} MB; the limit is "
            f"{STUDENT_MAX_TOTAL_UPLOAD_BYTES // (1024 * 1024)} MB in total -- please remove "
            "some files or upload smaller ones"
        )


class TooManyFilesError(Exception):
    def __init__(self, count: int) -> None:
        super().__init__(
            f"you chose {count} files; please upload at most {STUDENT_MAX_FILES} at once"
        )


class SubmissionNotFoundError(Exception):
    def __init__(self, submission_id: str) -> None:
        super().__init__(f"submission {submission_id!r} does not exist")
        self.submission_id = submission_id


# ── request/response models ──────────────────────────────


class SubmitDocumentsMetadata(BaseModel):
    """The manually-filled portion of the request -- contact info (never
    extracted, already collected by the widget's own contact step) plus
    preference fields that can never come from a document. cgpa_scale and
    desired_degree_level are Phase 1 additions beyond the original
    document-derived/manual split: Pass 2/3 extraction has no notion of
    CGPA scale at all (alumni_cgpa never tracked one either), and
    desired_degree_level can never be document-derivable -- a transcript
    states the PAST degree, never the one being applied for."""

    name: str = Field(max_length=255)
    email: EmailStr
    phone: str = Field(max_length=30)
    # Always False from the widget (2026-08-01 consolidation): the
    # standalone opt-in checkbox that used to set this on the contact
    # screen is gone -- the review screen's single mandatory `priority`
    # toggle (ReviewSubmissionRequest) is the one real "should a counsellor
    # reach out" signal now. Kept as a real, distinct DB column rather than
    # removed outright.
    consent_to_contact: bool = False

    cgpa_scale: CgpaScale = 4.0
    desired_degree_level: str = Field(max_length=100)
    desired_course: str | None = Field(default=None, max_length=255)
    budget_annual_gbp: float | None = Field(default=None, ge=0)
    preferred_countries: list[str] = Field(default_factory=list)
    intake_preference: str | None = Field(default=None, max_length=50)
    # never document-derivable -- same manual-only reasoning as the fields
    # above, not extraction (see StudentProfilePayload's own docstring for
    # why this is unrelated to alumni_got_scholarship)
    scholarship_required: bool | None = None

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, value: str) -> str:
        return validate_phone_format(value)


class FieldSourceInfo(BaseModel):
    """Simplified for the student-facing review screen -- just the
    filename(s) a value came from and whether sources disagreed, not the
    admin review-modal's internal upload_id (a student has no use for
    that). Mirrors alumni_merge.FieldSource, keyed by the WIDGET field
    name (see _FIELD_SOURCE_MAP), not the alumni_-prefixed one."""

    filenames: list[str] = Field(default_factory=list)
    conflicting: bool = False


class ExtractedFieldsResponse(BaseModel):
    """What Pass 2/3 actually found in the uploaded documents, before the
    student reviews/corrects it on the widget's review screen. A field
    left None means no document stated it -- the student fills it in
    manually there rather than the submission being blocked on it."""

    previous_major: str | None = None
    previous_degree_level: str | None = None
    cgpa: float | None = None
    grade_descriptor: str | None = None  # QUALITATIVE grade for the SAME
    # degree cgpa describes -- independent of it, not a fallback only used
    # when cgpa is absent (see StudentProfilePayload's own docstring)
    english_test: EnglishTestSchema | None = None
    work_experience_years: float | None = None
    publications_count: int | None = None
    visa_rejection_history: list[str] = Field(default_factory=list)
    # approximate mapping -- alumni_english_requirement_waived means "the
    # requirement was waived", not literally "prior education was in
    # English"; related, not identical (see StudentProfilePayload's own
    # previous_education_fully_english docstring). Surfaced as an editable,
    # sourced checkbox on the review screen rather than trusted blindly.
    previous_education_fully_english: bool | None = None
    moi_accepted: bool | None = None
    # Country of origin/passport nationality, and where the applicant
    # currently lives -- document-extractable like visa_rejection_history,
    # not manual-only like budget/preferred_countries/intake (roadmap.md
    # 9.8, widget collection un-deferred 2026-07-28).
    nationality: str | None = None
    current_residence_country: str | None = None


# extracted_fields' key -> the alumni_-prefixed field DocumentProfile/
# MergedProfile.field_sources actually uses; only the fields the review
# screen shows source tags for need an entry here.
_FIELD_SOURCE_MAP = {
    "previous_major": "alumni_previous_major",
    "previous_degree_level": "alumni_previous_degree_level",
    "cgpa": "alumni_cgpa",
    "grade_descriptor": "alumni_grade_descriptor",
    "english_test": "alumni_english_test_score",
    "work_experience_years": "alumni_work_experience_years",
    "publications_count": "alumni_publications_count",
    "visa_rejection_history": "alumni_visa_rejection_history",
    "previous_education_fully_english": "alumni_english_requirement_waived",
    "moi_accepted": "alumni_moi_accepted",
    "nationality": "alumni_nationality",
    "current_residence_country": "alumni_current_residence_country",
}


def _build_field_sources(merged: MergedProfile | None) -> dict[str, FieldSourceInfo]:
    if merged is None:
        return {}
    result: dict[str, FieldSourceInfo] = {}
    for widget_field, alumni_field in _FIELD_SOURCE_MAP.items():
        source = merged.field_sources.get(alumni_field)
        if source is None or not source.sources:
            continue
        result[widget_field] = FieldSourceInfo(
            filenames=[s.original_filename for s in source.sources],
            conflicting=source.conflicting,
        )
    return result


class SubmitDocumentsResponse(BaseModel):
    submission_id: str
    classification: WidgetSubmissionResponse  # a DRAFT, computed from the raw
    # extraction -- the widget's upload-flow UI never shows this directly;
    # it re-runs classification from the review screen's finalized values
    # via review_submission() instead
    extracted_fields: ExtractedFieldsResponse
    field_sources: dict[str, FieldSourceInfo] = Field(default_factory=dict)
    document_errors: dict[str, str] = Field(default_factory=dict)  # filename -> error, if any


class ReviewSubmissionRequest(BaseModel):
    """The widget's document-upload review screen, finalized: the
    document-derived fields the student may have corrected (previous_major,
    previous_degree_level, cgpa, grade_descriptor, english_test,
    work_experience, visa_rejection_history, previous_education_fully_english,
    moi_accepted), the preference fields that were always meant to be
    manual (budget_annual_gbp, preferred_countries, intake_preference),
    and cgpa_scale/desired_degree_level -- which, like the preference
    fields, can never come from a document (see SubmitDocumentsMetadata's
    own docstring) and so are collected HERE instead of before upload, not
    at submit_documents() time.

    cgpa is optional: a qualitative-only grading system (UK Honours
    classes, Masters Distinction/Merit/Pass) has no numeric CGPA at all --
    classify_profile()'s check_minimum_threshold() only requires cgpa OR
    grade_descriptor, not both.

    previous_education_fully_english/moi_accepted default to False when
    omitted -- matching StudentProfilePayload's own defaults for the chat
    flow -- but the review screen always sends an explicit value (checked
    or not), pre-filled from Pass 2/3 extraction when a document stated
    it."""

    previous_major: str = Field(max_length=255)
    previous_degree_level: str = Field(max_length=100)
    cgpa: float | None = None
    grade_descriptor: str | None = Field(default=None, max_length=255)
    cgpa_scale: CgpaScale = 4.0
    desired_degree_level: str = Field(max_length=100)
    desired_course: str | None = Field(default=None, max_length=255)
    english_test: EnglishTestSchema | None = None
    previous_education_fully_english: bool = False
    moi_accepted: bool = False
    work_experience: WorkExperienceSchema | None = None
    visa_rejection_history: list[str] = Field(default_factory=list)
    budget_annual_gbp: float | None = Field(default=None, ge=0)
    preferred_countries: list[str] = Field(default_factory=list)
    intake_preference: str | None = Field(default=None, max_length=50)
    scholarship_required: bool | None = None
    nationality: str | None = Field(default=None, max_length=100)
    current_residence_country: str | None = Field(default=None, max_length=100)
    # Mandatory admin-triage signal (2026-08-01) -- see StudentProfilePayload's
    # own docstring for why this is distinct from consent_to_contact.
    priority: Literal["high", "low"]


# ── storage: real documents go to the CRM's own upload API
# (app.services.file_storage, file_storage_provider="crm") as of
# 2026-10-01 -- storage_path is `crm://<url>`, resolved at read time via
# resolve_crm_url (R2 stays selectable, storage_path `r2://<key>` via
# resolve_r2_url, same one-column-scheme-prefix convention
# university_pdf_sources.storage_path already documents). load_pdf_bytes
# (pdf_sources.py) is kept as the READ path for any pre-existing
# `local://student-submissions/...` row uploaded before the original R2
# switch -- dual-read, no forced backfill of already-uploaded files. ──


async def _upload_document(settings: Settings, redis: Redis, filename: str, data: bytes) -> str:
    """Returns the new crm:// (or r2://, if file_storage_provider="r2")
    storage_path. Deliberately NOT wrapped in a try/except-and-degrade the
    way a text-extraction failure is elsewhere in this module -- a
    document this backend can't actually store has nothing for
    storage_path to point at, and silently accepting the submission
    anyway would mean a counsellor later clicks download on a row that
    can never resolve. Same "fail loudly, don't pretend to succeed"
    posture file_storage.py's own docstring already commits to; the route
    layer (widget.py) maps FileStorageNotConfiguredError/FileRejectedError
    to a real 503/422 rather than this propagating as a bare 500.

    key vs url: upload_file's returned `key` is only meaningful for R2
    (relative to r2_public_base_url); the CRM assigns its own final,
    unpredictable url, which is what gets stored instead for a crm://
    row -- see file_storage.py's own module docstring."""
    storage = get_file_storage(settings, redis)
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    key, url, _size = await upload_file(
        storage,
        data,
        filename,
        content_type,
        content_disposition=f'attachment; filename="{filename}"',
    )
    if settings.file_storage_provider == "crm":
        return f"crm://{url}"
    return f"r2://{key}"


# ── SQL ───────────────────────────────────────────────────

_INSERT_SUBMISSION = text("""
    INSERT INTO student_submissions (
        submission_id, previous_major, previous_degree_level, cgpa, grade_descriptor,
        english_test_type, english_test_score, work_experience_years, publications_count,
        visa_rejection_history, previous_education_fully_english, moi_accepted,
        cgpa_scale, desired_degree_level, desired_course,
        budget_annual_gbp, preferred_countries, intake_preference, scholarship_required,
        nationality, current_residence_country, priority
    ) VALUES (
        :submission_id, :previous_major, :previous_degree_level, :cgpa, :grade_descriptor,
        :english_test_type, :english_test_score, :work_experience_years, :publications_count,
        CAST(:visa_rejection_history AS TEXT[]), :previous_education_fully_english,
        :moi_accepted, :cgpa_scale, :desired_degree_level,
        :desired_course, :budget_annual_gbp, CAST(:preferred_countries AS TEXT[]),
        :intake_preference, :scholarship_required, :nationality, :current_residence_country,
        :priority
    )
    """)

_INSERT_CONTACT = text("""
    INSERT INTO student_submission_contacts
        (submission_id, name, email, phone, consent_to_contact)
    VALUES (:submission_id, :name, :email, :phone, :consent_to_contact)
    """)

_INSERT_DOCUMENT = text("""
    INSERT INTO student_submission_documents
        (document_id, submission_id, original_filename, storage_path,
         document_type, extraction_error, file_size_bytes)
    VALUES
        (:document_id, :submission_id, :original_filename, :storage_path,
         :document_type, :extraction_error, :file_size_bytes)
    """)

_SELECT_CONTACT_FOR_REVIEW = text("""
    SELECT name, email, phone FROM student_submission_contacts
    WHERE submission_id = :submission_id
    """)

_UPDATE_SUBMISSION_REVIEW = text("""
    UPDATE student_submissions SET
        previous_major = :previous_major,
        previous_degree_level = :previous_degree_level,
        cgpa = :cgpa,
        grade_descriptor = :grade_descriptor,
        english_test_type = :english_test_type,
        english_test_score = :english_test_score,
        work_experience_years = :work_experience_years,
        publications_count = :publications_count,
        visa_rejection_history = CAST(:visa_rejection_history AS TEXT[]),
        previous_education_fully_english = :previous_education_fully_english,
        moi_accepted = :moi_accepted,
        cgpa_scale = :cgpa_scale,
        desired_degree_level = :desired_degree_level,
        desired_course = :desired_course,
        budget_annual_gbp = :budget_annual_gbp,
        preferred_countries = CAST(:preferred_countries AS TEXT[]),
        intake_preference = :intake_preference,
        scholarship_required = :scholarship_required,
        nationality = :nationality,
        current_residence_country = :current_residence_country,
        priority = :priority
    WHERE submission_id = :submission_id
    RETURNING submission_id
    """)

# ── pipeline ──────────────────────────────────────────────


async def submit_documents(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    files: list[tuple[str, bytes]],
    metadata: SubmitDocumentsMetadata,
) -> SubmitDocumentsResponse:
    if not files:
        raise NoDocumentsError()
    total_bytes = sum(len(data) for _filename, data in files)
    if total_bytes > STUDENT_MAX_TOTAL_UPLOAD_BYTES:
        raise UploadTooLargeError(total_bytes)

    submission_id = f"sub-{uuid4().hex[:12]}"

    # ── stage 1: extract raw text for every file (mirrors
    # alumni.py's _stage_documents, minus the staging-table/batch state).
    # Files are independent, so they run concurrently (bounded) -- a scanned
    # PDF's OCR was making every later file in the upload wait behind it. ──
    started = time.monotonic()
    pdf_ocr = get_pdf_ocr(settings)
    concurrency = asyncio.Semaphore(DOCUMENT_CONCURRENCY)

    async def _extract_text(filename: str, data: bytes) -> tuple[str | None, str | None]:
        async with concurrency:
            try:
                return await asyncio.to_thread(extract_document_text, filename, data, pdf_ocr), None
            except Exception as exc:
                return None, str(exc)

    text_results = await asyncio.gather(*(_extract_text(f, d) for f, d in files))
    raw_texts = [raw for raw, _error in text_results]
    text_errors = [error for _raw, error in text_results]
    extract_seconds = time.monotonic() - started

    # ── stage 2: names shared across this call's files, detected BEFORE
    # redacting any single one of them ──
    shared_names = dedupe_names(
        [name for raw in raw_texts if raw is not None for name in detect_names(raw)]
    )

    # ── stage 3: redact each document against its own signals + the
    # shared list, then Pass 2 structured extraction. Documents are
    # independent, so they run concurrently (bounded; the shared Gemini rate
    # limiter still paces the actual calls), and each one's storage upload
    # overlaps its own extraction instead of waiting for it. Results are put
    # back in the files' original order so the merge input and the stored
    # rows stay deterministic. ──
    started = time.monotonic()
    llm = get_structured_llm(settings)

    async def _process_document(
        filename: str, data: bytes, raw_text: str | None, text_error: str | None
    ) -> tuple[dict[str, Any], DocumentProfile | None]:
        document_id = f"doc-{uuid4().hex[:12]}"
        extraction_error = text_error
        document_type: str | None = None
        document_profile: DocumentProfile | None = None

        # starts now, awaited below: the file is stored while the LLM reads it
        upload = asyncio.create_task(_upload_document(settings, redis, filename, data))
        try:
            if raw_text is not None:
                redaction = redact_pii(raw_text, extra_names=shared_names)
                try:
                    async with concurrency:
                        extracted = await extract_profile(llm, redaction.text)
                    document_type = extracted.document_type
                    document_profile = DocumentProfile(
                        upload_id=document_id, original_filename=filename, profile=extracted
                    )
                except LLMRateLimitError:
                    extraction_error = (
                        "we couldn't automatically read this document right now (high demand) -- "
                        "please review and fill in the fields below manually"
                    )
                except Exception as exc:
                    # Real, confirmed crash (2026-07-31): gemini-3.1-flash-lite is
                    # documented elsewhere in this codebase as unreliable at
                    # structured self-report, and a real LLMOutputError here
                    # ("gemini returned no parsed DocumentExtraction output") was
                    # propagating uncaught, 500ing the WHOLE request over ONE
                    # document's extraction failing -- same class of bug
                    # rank_candidates/generate_improvement_advice already guard
                    # against for the reasoning call. Broad on purpose, same
                    # justification: this call's real failure shapes aren't
                    # limited to LLMOutputError (a broken API key raises a
                    # provider-specific exception outside this codebase's own
                    # exception types entirely -- real-verified elsewhere this
                    # session). Degrades this ONE document via the existing
                    # document_errors/extraction_error mechanism -- the student
                    # still reaches the review screen and can fill in every
                    # field manually, same as the text-extraction-failure and
                    # merge-failure paths already handle per-record isolation.
                    logger.warning(
                        "document extraction failed for %r (%s: %s) -- degrading to manual review",
                        filename,
                        type(exc).__name__,
                        exc,
                    )
                    extraction_error = (
                        "we couldn't automatically read this document -- please review and fill "
                        "in the fields below manually"
                    )
            storage_path = await upload
        finally:
            if not upload.done():
                upload.cancel()

        return (
            {
                "document_id": document_id,
                "original_filename": filename,
                "storage_path": storage_path,
                "document_type": document_type,
                "extraction_error": extraction_error,
                "file_size_bytes": len(data),
            },
            document_profile,
        )

    tasks = [
        asyncio.create_task(_process_document(filename, data, raw_text, text_error))
        for (filename, data), raw_text, text_error in zip(
            files, raw_texts, text_errors, strict=True
        )
    ]
    try:
        processed = await asyncio.gather(*tasks)
    except BaseException:
        # a storage failure is deliberately fatal (see _upload_document) --
        # don't leave the sibling documents running in the background
        for task in tasks:
            task.cancel()
        raise

    document_records = [record for record, _profile in processed]
    document_profiles = [profile for _record, profile in processed if profile is not None]
    document_errors: dict[str, str] = {
        record["original_filename"]: record["extraction_error"]
        for record in document_records
        if record["extraction_error"] is not None
    }
    extraction_seconds = time.monotonic() - started

    # ── Pass 3: AI merge over successfully-extracted documents ──
    started = time.monotonic()
    merge_error: str | None = None
    try:
        merged = await merge_documents(llm, document_profiles)
    except Exception as exc:
        merged = None
        merge_error = str(exc)
    logger.info(
        "submit_documents timing: %d file(s), text %.1fs, extract+store %.1fs, merge %.1fs",
        len(files),
        extract_seconds,
        extraction_seconds,
        time.monotonic() - started,
    )

    profile = merged.profile if merged is not None else ExtractedAlumniProfile()

    # ── what Pass 2/3 actually found, independent of whether it's enough
    # to classify -- the review screen shows this regardless ──
    english_test = (
        EnglishTestSchema(
            test_type=profile.alumni_english_test_type, score=profile.alumni_english_test_score
        )
        if profile.alumni_english_test_type is not None
        else None
    )
    work_experience = (
        WorkExperienceSchema(
            years=profile.alumni_work_experience_years or 0,
            publications_count=profile.alumni_publications_count or 0,
        )
        if (profile.alumni_work_experience_years or 0) > 0
        else None
    )
    extracted_fields = ExtractedFieldsResponse(
        previous_major=profile.alumni_previous_major,
        previous_degree_level=profile.alumni_previous_degree_level,
        cgpa=profile.alumni_cgpa,
        grade_descriptor=profile.alumni_grade_descriptor,
        english_test=english_test,
        work_experience_years=profile.alumni_work_experience_years,
        publications_count=profile.alumni_publications_count,
        visa_rejection_history=profile.alumni_visa_rejection_history,
        previous_education_fully_english=profile.alumni_english_requirement_waived,
        moi_accepted=profile.alumni_moi_accepted,
        nationality=profile.alumni_nationality,
        current_residence_country=profile.alumni_current_residence_country,
    )
    field_sources = _build_field_sources(merged)

    core_problems: list[str] = []
    if not profile.alumni_previous_major:
        core_problems.append("previous_major could not be determined from your documents")
    if not profile.alumni_previous_degree_level:
        core_problems.append("previous_degree_level could not be determined from your documents")
    if profile.alumni_cgpa is None and not profile.alumni_grade_descriptor:
        core_problems.append(
            "cgpa could not be determined from your documents "
            "(no numeric CGPA/GPA or qualitative grade found)"
        )
    if merge_error is not None:
        core_problems.append(f"document processing failed: {merge_error}")

    if core_problems:
        classification = WidgetSubmissionResponse(status="incomplete", problems=core_problems)
    else:
        assert profile.alumni_previous_major is not None
        assert profile.alumni_previous_degree_level is not None
        student_payload = StudentProfilePayload(
            name=metadata.name,
            email=metadata.email,
            phone=metadata.phone,
            previous_major=profile.alumni_previous_major,
            previous_degree_level=profile.alumni_previous_degree_level,
            cgpa=profile.alumni_cgpa,
            grade_descriptor=profile.alumni_grade_descriptor,
            cgpa_scale=metadata.cgpa_scale,
            desired_degree_level=metadata.desired_degree_level,
            desired_course=metadata.desired_course,
            preferred_countries=metadata.preferred_countries,
            budget_annual_gbp=metadata.budget_annual_gbp,
            intake_preference=metadata.intake_preference,
            scholarship_required=metadata.scholarship_required,
            english_test=english_test,
            # approximate mapping -- alumni_english_requirement_waived means
            # "the requirement was waived", not literally "prior education
            # was in English"; the two concepts are related but not
            # identical. Flagged, not silently assumed equivalent.
            previous_education_fully_english=bool(profile.alumni_english_requirement_waived),
            moi_accepted=bool(profile.alumni_moi_accepted),
            visa_rejection_history=profile.alumni_visa_rejection_history,
            work_experience=work_experience,
            nationality=profile.alumni_nationality,
            current_residence_country=profile.alumni_current_residence_country,
            # not yet known -- the review screen is where this is actually
            # asked (see ReviewSubmissionRequest). Never read by
            # classify_profile()/check_minimum_threshold(), so this draft-
            # only placeholder has zero effect on this classification.
            priority="low",
        )
        classification = classify_profile(student_payload)

    # ── persist: ALWAYS, regardless of classification outcome or consent
    # (explicit decision -- consent only affects counsellor priority) ──
    async with engine.begin() as conn:
        await conn.execute(
            _INSERT_SUBMISSION,
            {
                "submission_id": submission_id,
                "previous_major": profile.alumni_previous_major,
                "previous_degree_level": profile.alumni_previous_degree_level,
                "cgpa": profile.alumni_cgpa,
                "grade_descriptor": profile.alumni_grade_descriptor,
                "english_test_type": profile.alumni_english_test_type,
                "english_test_score": profile.alumni_english_test_score,
                "work_experience_years": profile.alumni_work_experience_years,
                "publications_count": profile.alumni_publications_count,
                "visa_rejection_history": profile.alumni_visa_rejection_history,
                "previous_education_fully_english": profile.alumni_english_requirement_waived,
                "moi_accepted": profile.alumni_moi_accepted,
                "cgpa_scale": metadata.cgpa_scale,
                "desired_degree_level": metadata.desired_degree_level,
                "desired_course": metadata.desired_course,
                "budget_annual_gbp": metadata.budget_annual_gbp,
                "preferred_countries": metadata.preferred_countries,
                "intake_preference": metadata.intake_preference,
                "scholarship_required": metadata.scholarship_required,
                "nationality": profile.alumni_nationality,
                "current_residence_country": profile.alumni_current_residence_country,
                # not yet known at upload time -- review_submission's own
                # UPDATE sets the real value once the student answers it
                "priority": None,
            },
        )
        await conn.execute(
            _INSERT_CONTACT,
            {
                "submission_id": submission_id,
                "name": metadata.name,
                "email": metadata.email,
                "phone": metadata.phone,
                "consent_to_contact": metadata.consent_to_contact,
            },
        )
        for record in document_records:
            await conn.execute(_INSERT_DOCUMENT, {"submission_id": submission_id, **record})

    return SubmitDocumentsResponse(
        submission_id=submission_id,
        classification=classification,
        extracted_fields=extracted_fields,
        field_sources=field_sources,
        document_errors=document_errors,
    )


async def review_submission(
    engine: AsyncEngine, submission_id: str, review: ReviewSubmissionRequest
) -> WidgetSubmissionResponse:
    """The document-upload review screen's finalize step: the student's
    corrected/completed values overwrite the row submit_documents()
    persisted from the raw extraction, and classify_profile() re-runs on
    them. Public, unauthenticated -- the same browser session continuing
    its own just-created submission, not a CRM/admin action (contrast
    with set_counsellor_verified below, which IS behind the shared-secret
    gate)."""
    async with engine.connect() as conn:
        contact = (
            await conn.execute(_SELECT_CONTACT_FOR_REVIEW, {"submission_id": submission_id})
        ).first()
    if contact is None:
        raise SubmissionNotFoundError(submission_id)

    classification = classify_profile(
        StudentProfilePayload(
            name=contact.name,
            email=contact.email,
            phone=contact.phone,
            previous_major=review.previous_major,
            previous_degree_level=review.previous_degree_level,
            cgpa=review.cgpa,
            grade_descriptor=review.grade_descriptor,
            cgpa_scale=review.cgpa_scale,
            desired_degree_level=review.desired_degree_level,
            desired_course=review.desired_course,
            preferred_countries=review.preferred_countries,
            budget_annual_gbp=review.budget_annual_gbp,
            intake_preference=review.intake_preference,
            scholarship_required=review.scholarship_required,
            english_test=review.english_test,
            previous_education_fully_english=review.previous_education_fully_english,
            moi_accepted=review.moi_accepted,
            visa_rejection_history=review.visa_rejection_history,
            work_experience=review.work_experience,
            nationality=review.nationality,
            current_residence_country=review.current_residence_country,
            priority=review.priority,
        )
    )

    async with engine.begin() as conn:
        await conn.execute(
            _UPDATE_SUBMISSION_REVIEW,
            {
                "submission_id": submission_id,
                "previous_major": review.previous_major,
                "previous_degree_level": review.previous_degree_level,
                "cgpa": review.cgpa,
                "grade_descriptor": review.grade_descriptor,
                "english_test_type": review.english_test.test_type if review.english_test else None,
                "english_test_score": review.english_test.score if review.english_test else None,
                "work_experience_years": (
                    review.work_experience.years if review.work_experience else None
                ),
                "publications_count": (
                    review.work_experience.publications_count if review.work_experience else None
                ),
                "visa_rejection_history": review.visa_rejection_history,
                "previous_education_fully_english": review.previous_education_fully_english,
                "moi_accepted": review.moi_accepted,
                "cgpa_scale": review.cgpa_scale,
                "desired_degree_level": review.desired_degree_level,
                "desired_course": review.desired_course,
                "budget_annual_gbp": review.budget_annual_gbp,
                "preferred_countries": review.preferred_countries,
                "intake_preference": review.intake_preference,
                "scholarship_required": review.scholarship_required,
                "nationality": review.nationality,
                "current_residence_country": review.current_residence_country,
                "priority": review.priority,
            },
        )
    return classification


# ── admin lead-visibility Phase 1 (2026-07-31): fire-and-forget
# persistence, called via FastAPI BackgroundTasks from the widget/matching
# routes AFTER each real response is already built -- never awaited by the
# request itself, never allowed to raise back into a background task
# (Starlette would just log an unhandled exception; catching explicitly
# here gives a clearer, service-owned log line instead). Zero effect on
# student-facing behavior, response shape, or timing either way. ──


async def persist_chat_submission(
    engine: AsyncEngine, submission_id: str, profile: StudentProfilePayload
) -> None:
    """Chat flow previously had ZERO persistence at all (confirmed real
    finding, 2026-07-31) -- this is Stage 1's fire-and-forget write,
    reusing the EXACT same _INSERT_SUBMISSION/_INSERT_CONTACT statements
    the document-upload flow already writes with, so both flows land in
    the same real tables/shape. consent_to_contact is False here (never
    True) -- neither flow has a real consent checkbox anymore (2026-08-01
    consolidation, see SubmitDocumentsMetadata's own docstring); defaulting
    to True would overclaim consent that was never actually asked for."""
    try:
        async with engine.begin() as conn:
            await conn.execute(
                _INSERT_SUBMISSION,
                {
                    "submission_id": submission_id,
                    "previous_major": profile.previous_major,
                    "previous_degree_level": profile.previous_degree_level,
                    "cgpa": profile.cgpa,
                    "grade_descriptor": profile.grade_descriptor,
                    "english_test_type": (
                        profile.english_test.test_type if profile.english_test else None
                    ),
                    "english_test_score": (
                        profile.english_test.score if profile.english_test else None
                    ),
                    "work_experience_years": (
                        profile.work_experience.years if profile.work_experience else None
                    ),
                    "publications_count": (
                        profile.work_experience.publications_count
                        if profile.work_experience
                        else None
                    ),
                    "visa_rejection_history": profile.visa_rejection_history,
                    "previous_education_fully_english": profile.previous_education_fully_english,
                    "moi_accepted": profile.moi_accepted,
                    "cgpa_scale": profile.cgpa_scale,
                    "desired_degree_level": profile.desired_degree_level,
                    "desired_course": profile.desired_course,
                    "budget_annual_gbp": profile.budget_annual_gbp,
                    "preferred_countries": profile.preferred_countries,
                    "intake_preference": profile.intake_preference,
                    "scholarship_required": profile.scholarship_required,
                    "nationality": profile.nationality,
                    "current_residence_country": profile.current_residence_country,
                    "priority": profile.priority,
                },
            )
            await conn.execute(
                _INSERT_CONTACT,
                {
                    "submission_id": submission_id,
                    "name": profile.name,
                    "email": profile.email,
                    "phone": profile.phone,
                    "consent_to_contact": False,
                },
            )
    except Exception as exc:
        logger.warning(
            "chat-flow submission persistence failed for %r (%s: %s) -- "
            "the student's response was unaffected, this lead is simply not saved",
            submission_id,
            type(exc).__name__,
            exc,
        )
