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
(explicit decision) -- consent_to_contact only affects counsellor
follow-up priority, never storage. Raw documents ARE kept, unlike the
alumni pipeline's "never store raw documents" policy: this is a live
student's own materials for counsellor review, not a stripped-forever
third-party historical record.
"""

import asyncio
import logging
import mimetypes
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.alumni import MAX_DOCUMENT_BYTES
from app.services.alumni_extraction import (
    EnglishTestSchema,
    ExtractedAlumniProfile,
    extract_document_text,
    extract_profile,
)
from app.services.alumni_merge import DocumentProfile, MergedProfile, merge_documents
from app.services.llm import LLMRateLimitError, get_structured_llm
from app.services.ocr import get_pdf_ocr
from app.services.pdf_sources import load_pdf_bytes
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


class NoDocumentsError(Exception):
    def __init__(self) -> None:
        super().__init__("at least one document must be uploaded")


class SubmissionNotFoundError(Exception):
    def __init__(self, submission_id: str) -> None:
        super().__init__(f"submission {submission_id!r} does not exist")
        self.submission_id = submission_id


class DocumentNotFoundError(Exception):
    def __init__(self, document_id: str, detail: str | None = None) -> None:
        super().__init__(detail or f"document {document_id!r} does not exist for this submission")
        self.document_id = document_id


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


class SubmissionDocumentInfo(BaseModel):
    document_id: str
    original_filename: str
    document_type: str | None
    extraction_error: str | None
    uploaded_at: datetime


class SubmissionDetail(BaseModel):
    """CRM/admin read model -- personal info + raw document metadata + AI
    response + extracted info, joined from all four tables. Phase 1:
    ai_reasoning/ai_model_used/recommended_university_ids are always
    null/empty."""

    submission_id: str
    previous_major: str | None
    previous_degree_level: str | None
    cgpa: float | None
    grade_descriptor: str | None
    english_test_type: str | None
    english_test_score: float | None
    work_experience_years: float | None
    publications_count: int | None
    visa_rejection_history: list[str]
    previous_education_fully_english: bool | None
    moi_accepted: bool | None
    cgpa_scale: float
    desired_degree_level: str | None
    desired_course: str | None
    budget_annual_gbp: float | None
    preferred_countries: list[str]
    intake_preference: str | None
    scholarship_required: bool | None
    nationality: str | None
    current_residence_country: str | None
    ai_reasoning: str | None
    ai_model_used: str | None
    recommended_university_ids: list[str]
    counsellor_verified: bool
    created_at: datetime
    name: str
    email: str
    phone: str
    consent_to_contact: bool
    documents: list[SubmissionDocumentInfo]


class SubmissionSummary(BaseModel):
    """Admin list view. `stale` is computed at query time (unverified AND
    older than 60 days) -- never a stored column, so it can't drift out
    of date the way a cached boolean would."""

    submission_id: str
    name: str
    email: str
    counsellor_verified: bool
    consent_to_contact: bool
    created_at: datetime
    stale: bool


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


# ── storage (reuses pdf_sources.load_pdf_bytes for reads; writes are
# independent of save_pdf since that validates PDF-only magic bytes,
# too restrictive for docx/txt student uploads) ──


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


async def _save_document_bytes(settings: Settings, storage_path: str, data: bytes) -> None:
    path = Path(settings.pdf_storage_dir) / storage_path.removeprefix("local://")
    await asyncio.to_thread(_write_bytes, path, data)


# ── SQL ───────────────────────────────────────────────────

_INSERT_SUBMISSION = text("""
    INSERT INTO student_submissions (
        submission_id, previous_major, previous_degree_level, cgpa, grade_descriptor,
        english_test_type, english_test_score, work_experience_years, publications_count,
        visa_rejection_history, previous_education_fully_english, moi_accepted,
        cgpa_scale, desired_degree_level, desired_course,
        budget_annual_gbp, preferred_countries, intake_preference, scholarship_required,
        nationality, current_residence_country
    ) VALUES (
        :submission_id, :previous_major, :previous_degree_level, :cgpa, :grade_descriptor,
        :english_test_type, :english_test_score, :work_experience_years, :publications_count,
        CAST(:visa_rejection_history AS TEXT[]), :previous_education_fully_english,
        :moi_accepted, :cgpa_scale, :desired_degree_level,
        :desired_course, :budget_annual_gbp, CAST(:preferred_countries AS TEXT[]),
        :intake_preference, :scholarship_required, :nationality, :current_residence_country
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
         document_type, extraction_error)
    VALUES
        (:document_id, :submission_id, :original_filename, :storage_path,
         :document_type, :extraction_error)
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
        current_residence_country = :current_residence_country
    WHERE submission_id = :submission_id
    RETURNING submission_id
    """)

_SELECT_SUBMISSION = text("""
    SELECT s.*, c.name, c.email, c.phone, c.consent_to_contact
    FROM student_submissions s
    JOIN student_submission_contacts c ON c.submission_id = s.submission_id
    WHERE s.submission_id = :submission_id
    """)

_SELECT_DOCUMENTS_FOR_SUBMISSION = text("""
    SELECT document_id, original_filename, document_type, extraction_error, uploaded_at
    FROM student_submission_documents
    WHERE submission_id = :submission_id
    ORDER BY uploaded_at
    """)

_SELECT_RECOMMENDATIONS_FOR_SUBMISSION = text("""
    SELECT master_university_id FROM student_submission_recommendations
    WHERE submission_id = :submission_id
    ORDER BY rank
    """)

_SELECT_SUBMISSIONS_LIST = text("""
    SELECT s.submission_id, c.name, c.email, s.counsellor_verified, c.consent_to_contact,
           s.created_at,
           (NOT s.counsellor_verified AND s.created_at < NOW() - INTERVAL '60 days') AS stale
    FROM student_submissions s
    JOIN student_submission_contacts c ON c.submission_id = s.submission_id
    ORDER BY s.created_at DESC
    """)

_SELECT_DOCUMENT_FOR_DOWNLOAD = text("""
    SELECT storage_path, original_filename FROM student_submission_documents
    WHERE submission_id = :submission_id AND document_id = :document_id
    """)

_UPDATE_COUNSELLOR_VERIFIED = text("""
    UPDATE student_submissions SET counsellor_verified = :counsellor_verified
    WHERE submission_id = :submission_id
    RETURNING submission_id
    """)


# ── pipeline ──────────────────────────────────────────────


async def submit_documents(
    engine: AsyncEngine,
    settings: Settings,
    files: list[tuple[str, bytes]],
    metadata: SubmitDocumentsMetadata,
) -> SubmitDocumentsResponse:
    if not files:
        raise NoDocumentsError()

    submission_id = f"sub-{uuid4().hex[:12]}"

    # ── stage 1: extract raw text for every file (mirrors
    # alumni.py's _stage_documents, minus the staging-table/batch state) ──
    pdf_ocr = get_pdf_ocr(settings)
    raw_texts: list[str | None] = []
    text_errors: list[str | None] = []
    for filename, data in files:
        if len(data) > MAX_DOCUMENT_BYTES:
            raw_texts.append(None)
            text_errors.append(f"file is {len(data)} bytes; the limit is {MAX_DOCUMENT_BYTES}")
            continue
        try:
            raw_texts.append(
                await asyncio.to_thread(extract_document_text, filename, data, pdf_ocr)
            )
            text_errors.append(None)
        except Exception as exc:
            raw_texts.append(None)
            text_errors.append(str(exc))

    # ── stage 2: names shared across this call's files, detected BEFORE
    # redacting any single one of them ──
    shared_names = dedupe_names(
        [name for raw in raw_texts if raw is not None for name in detect_names(raw)]
    )

    # ── stage 3: redact each document against its own signals + the
    # shared list, then Pass 2 structured extraction ──
    llm = get_structured_llm(settings)
    document_records: list[dict[str, Any]] = []
    document_profiles: list[DocumentProfile] = []
    document_errors: dict[str, str] = {}

    for (filename, data), raw_text, text_error in zip(files, raw_texts, text_errors, strict=True):
        document_id = f"doc-{uuid4().hex[:12]}"
        extraction_error = text_error
        document_type: str | None = None

        if raw_text is not None:
            redaction = redact_pii(raw_text, extra_names=shared_names)
            try:
                extracted = await extract_profile(llm, redaction.text)
                document_type = extracted.document_type
                document_profiles.append(
                    DocumentProfile(
                        upload_id=document_id, original_filename=filename, profile=extracted
                    )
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
                    "we couldn't automatically read this document -- please review and fill in "
                    "the fields below manually"
                )

        if extraction_error is not None:
            document_errors[filename] = extraction_error

        # ID-only storage path, never the raw filename -- avoids path
        # traversal from a hostile filename entirely, by construction
        # (matches app/services/pdf_sources.py's own pattern).
        storage_path = f"local://student-submissions/{document_id}"
        await _save_document_bytes(settings, storage_path, data)
        document_records.append(
            {
                "document_id": document_id,
                "original_filename": filename,
                "storage_path": storage_path,
                "document_type": document_type,
                "extraction_error": extraction_error,
            }
        )

    # ── Pass 3: AI merge over successfully-extracted documents ──
    merge_error: str | None = None
    try:
        merged = await merge_documents(llm, document_profiles)
    except Exception as exc:
        merged = None
        merge_error = str(exc)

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
            },
        )
    return classification


# ── CRM / admin reads ─────────────────────────────────────


async def get_submission(engine: AsyncEngine, submission_id: str) -> SubmissionDetail:
    async with engine.connect() as conn:
        row = (
            (await conn.execute(_SELECT_SUBMISSION, {"submission_id": submission_id}))
            .mappings()
            .first()
        )
        if row is None:
            raise SubmissionNotFoundError(submission_id)
        doc_rows = (
            await conn.execute(_SELECT_DOCUMENTS_FOR_SUBMISSION, {"submission_id": submission_id})
        ).all()
        rec_rows = (
            await conn.execute(
                _SELECT_RECOMMENDATIONS_FOR_SUBMISSION, {"submission_id": submission_id}
            )
        ).all()

    data = dict(row)
    return SubmissionDetail(
        **data,
        recommended_university_ids=[r.master_university_id for r in rec_rows],
        documents=[SubmissionDocumentInfo(**dict(d._mapping)) for d in doc_rows],
    )


async def list_submissions(engine: AsyncEngine) -> list[SubmissionSummary]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_SUBMISSIONS_LIST)).all()
    return [SubmissionSummary(**dict(r._mapping)) for r in rows]


async def get_submission_document_bytes(
    engine: AsyncEngine, settings: Settings, submission_id: str, document_id: str
) -> tuple[bytes, str, str]:
    """Returns (bytes, original_filename, guessed_media_type).

    Real finding (2026-07-31): most historical student-submission
    documents' physical files are no longer present on the real dev disk
    (199/212 real rows, confirmed via a real directory listing) -- only
    the row survives. `load_pdf_bytes` raises a raw FileNotFoundError in
    that case, which would otherwise 500 both this function's real
    callers (crm_get_document, admin_get_document) instead of a clean
    404 -- translated into the same DocumentNotFoundError the missing-row
    case already uses, with an accurate detail message."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                _SELECT_DOCUMENT_FOR_DOWNLOAD,
                {"submission_id": submission_id, "document_id": document_id},
            )
        ).first()
    if row is None:
        raise DocumentNotFoundError(document_id)
    try:
        data = await load_pdf_bytes(settings, row.storage_path)
    except FileNotFoundError as exc:
        raise DocumentNotFoundError(
            document_id,
            detail=f"document {document_id!r} exists but its original file is no longer available",
        ) from exc
    media_type = mimetypes.guess_type(row.original_filename)[0] or "application/octet-stream"
    return data, row.original_filename, media_type


async def set_counsellor_verified(
    engine: AsyncEngine, submission_id: str, counsellor_verified: bool
) -> None:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _UPDATE_COUNSELLOR_VERIFIED,
                {"submission_id": submission_id, "counsellor_verified": counsellor_verified},
            )
        ).first()
    if row is None:
        raise SubmissionNotFoundError(submission_id)
