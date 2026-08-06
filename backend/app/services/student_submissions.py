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
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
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
from app.services.display_labels import (
    candidate_confidence_label,
    candidate_source_label,
    path_label,
    priority_label,
    review_status_label,
)
from app.services.file_storage import get_file_storage, resolve_r2_url, upload_file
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


class AiResponseNotFoundError(Exception):
    def __init__(self, ai_response_id: int) -> None:
        super().__init__(f"AI response {ai_response_id} does not exist")
        self.ai_response_id = ai_response_id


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


class SubmissionDocumentInfo(BaseModel):
    document_id: str
    original_filename: str
    document_type: str | None
    extraction_error: str | None
    uploaded_at: datetime
    file_size_bytes: int | None  # migration b3d9f27a5e61; NULL for pre-migration documents


class RecordCandidateSummary(BaseModel):
    """List-view slice of RankedCandidate (matching_reasoning.py) -- just
    what the admin records list needs to judge a recommendation at a
    glance, not the full candidate shape.

    confidence_label (2026-08-01, plain-language display pass, roadmap.md
    §9.17 follow-up): the display_labels.py mapping for meets_threshold --
    additive, meets_threshold itself is untouched and still the source of
    truth; this is purely a human-readable string alongside it.

    source/source_label (2026-08-02, real bug fix): which of the 3 matching
    tiers produced THIS specific candidate -- alumni_id alone can no longer
    tell a real approved-corpus candidate apart from a real plain-fallback
    one (both have alumni_id=None) now that a single response can mix all
    three. Defaults to "alumni" or "fallback" (never "approved_corpus") for
    any response_json stored before this field existed -- see
    _parse_ranked_candidates' own comment for why that default is safe."""

    university_name: str
    meets_threshold: bool
    confidence_label: str
    rank: int
    justification: str
    alumni_id: str | None = None
    source: str = "fallback"
    source_label: str = "Based on matching the student's profile against university data"


class SubmissionAiResponseDetail(BaseModel):
    """Phase 4 (CRM API, 2026-07-31): the real stored recommendation(s)
    for THIS submission -- what GET /admin/records already exposes across
    ALL records flattened into one list, scoped down to a single
    submission_id here so a CRM/admin caller who already has one doesn't
    have to fetch and filter the whole records list themselves. A list,
    not a single object: a record that retried /matching/search has more
    than one real row, oldest first.

    path_label/review_status_label (2026-08-01): same display_labels.py
    mapping RecordListItem uses -- see that model's own docstring."""

    ai_response_id: int
    created_at: datetime
    review_status: str | None
    review_status_label: str
    path: str
    path_label: str
    opening_message: str | None
    closing_advice: str | None
    improvement_advice: str | None
    data_quality_note: str | None
    ranked_candidates: list[RecordCandidateSummary]


class SubmissionDetail(BaseModel):
    """CRM/admin read model -- personal info + raw document metadata +
    extracted info, joined from all four original tables, PLUS
    ai_responses (Phase 4: the real recommendation(s) persisted by Phase
    1, with their Phase 2 review_status). ai_reasoning/ai_model_used/
    recommended_university_ids are a separate, still-unbuilt mechanism
    (student_submissions.ai_reasoning/.ai_model_used columns and the
    student_submission_recommendations join table) reserved for the
    approved-corpus work in roadmap.md §9.15 -- always null/empty until
    that phase exists; ai_responses above is the real, populated source
    of recommendation data today, not those three fields."""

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
    # Nullable: NULL for any submission created before this column existed,
    # or a document-upload submission still sitting at submit_documents()'s
    # draft stage (review_submission is what actually sets a real value) --
    # see StudentProfilePayload's own docstring for what this drives.
    priority: str | None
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
    ai_responses: list[SubmissionAiResponseDetail] = Field(default_factory=list)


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


class RecordListItem(BaseModel):
    """Admin record-review list view (renamed from LeadListItem, 2026-08-01
    -- this dataset feeds the future approved-corpus work, roadmap.md
    §9.15, so "records" reflects that better than "leads" and avoids
    confusion with the separate /submissions page, which is document-
    download only). One row PER STORED AI RESPONSE, not per record -- a
    record that retried /matching/search (the widget's own "Try again")
    has multiple real recommendation rows, each independently reviewable,
    since review_status lives on student_submission_ai_responses, not on
    student_submissions (that table's own counsellor_verified covers the
    whole record, a separate, coarser concept).

    Built from response_json's own dict shape via plain .get() access
    rather than importing MatchResult/RankedCandidate from matching.py --
    same decoupling reasoning as persist_ai_response's docstring, and
    tolerates an older/newer response_json shape gracefully instead of a
    hard schema dependency.

    path_label/review_status_label/improvement_advice/data_quality_note
    (2026-08-01, plain-language display pass): the display_labels.py
    mapping, plus two fields this model was real-confirmed to be missing
    despite SubmissionAiResponseDetail already having them (same
    underlying response_json, same real gap) -- both meaningful admin-
    review signals, now included here too."""

    ai_response_id: int
    submission_id: str
    name: str
    email: str
    previous_major: str | None
    desired_degree_level: str | None
    desired_course: str | None
    created_at: datetime
    review_status: str | None
    review_status_label: str
    path: str
    path_label: str
    opening_message: str | None
    closing_advice: str | None
    improvement_advice: str | None
    data_quality_note: str | None
    ranked_candidates: list[RecordCandidateSummary]


class LeadListItem(BaseModel):
    """Admin lead-management list view (Feature 2, 2026-08-01) -- ONE ROW
    PER STUDENT (submission_id), unlike RecordListItem's one-row-per-AI-
    response shape: a lead is a person to follow up with, not an individual
    recommendation run to audit. Only the most recent AI response (if any)
    is consulted for suggested_universities -- a retried /matching/search
    doesn't multiply a lead into several rows the way it does on /records.

    suggested_universities is names only (no confidence/justification, per
    spec) -- empty list means either no AI response has ever been stored
    for this submission, or one was stored with zero ranked_candidates
    (e.g. a real no_match with no near-miss universities either); the
    frontend renders both cases as "No suggestion", since the distinction
    isn't actionable for lead triage."""

    submission_id: str
    name: str
    email: str
    phone: str
    review_status: str | None
    review_status_label: str
    priority: str | None
    priority_label: str
    created_at: datetime
    suggested_universities: list[str]
    document_count: int


class ChangeContactEmailRequest(BaseModel):
    """Widget-side email-change, mid email-OTP-unlock flow (Sprint 8/9.x) --
    same public/unauthenticated trust boundary as ReviewSubmissionRequest."""

    email: EmailStr


class ReviewAiResponseRequest(BaseModel):
    review_status: Literal["approved", "flagged"]


class ReviewAiResponseResponse(BaseModel):
    ai_response_id: int
    submission_id: str
    review_status: str | None
    review_status_label: str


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


# ── storage: real documents go to R2 (app.services.file_storage) as of
# 2026-08-06 -- storage_path is now `r2://<key>`, resolved at read time via
# resolve_r2_url, same one-column-scheme-prefix convention
# university_pdf_sources.storage_path already documents. load_pdf_bytes
# (pdf_sources.py) is kept as the READ path for any pre-existing
# `local://student-submissions/...` row uploaded before this switch --
# dual-read, no forced backfill of already-uploaded files. ──


async def _upload_document(settings: Settings, filename: str, data: bytes) -> str:
    """Returns the new r2:// storage_path. Deliberately NOT wrapped in a
    try/except-and-degrade the way a text-extraction failure is elsewhere
    in this module -- a document this backend can't actually store has
    nothing for storage_path to point at, and silently accepting the
    submission anyway would mean a counsellor later clicks download on a
    row that can never resolve. Same "fail loudly, don't pretend to
    succeed" posture file_storage.py's own docstring already commits to;
    the route layer (widget.py) maps FileStorageNotConfiguredError to a
    real 503 rather than this propagating as a bare 500."""
    storage = get_file_storage(settings)
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    key, _url, _size = await upload_file(
        storage,
        data,
        filename,
        content_type,
        content_disposition=f'attachment; filename="{filename}"',
    )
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

# Admin lead-visibility Phase 1 (migration c7f1a94e2b83): one row per real
# AI response, never overwritten -- see that migration's own docstring for
# why this is a separate table from student_submission_recommendations.
_INSERT_AI_RESPONSE = text("""
    INSERT INTO student_submission_ai_responses (submission_id, response_json)
    VALUES (:submission_id, CAST(:response_json AS JSONB))
    """)

_SELECT_CONTACT_FOR_REVIEW = text("""
    SELECT name, email, phone FROM student_submission_contacts
    WHERE submission_id = :submission_id
    """)

# Email-OTP unlock (Sprint 8/9.x): the resend-otp endpoint always sends to
# whatever is CURRENTLY on file, never a caller-supplied address (that would
# let /resend-otp be used to spam an arbitrary email) -- reuses the exact
# same contact row _SELECT_CONTACT_FOR_REVIEW already reads.
_UPDATE_CONTACT_EMAIL = text("""
    UPDATE student_submission_contacts SET email = :email
    WHERE submission_id = :submission_id
    RETURNING submission_id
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

_SELECT_SUBMISSION = text("""
    SELECT s.*, c.name, c.email, c.phone, c.consent_to_contact
    FROM student_submissions s
    JOIN student_submission_contacts c ON c.submission_id = s.submission_id
    WHERE s.submission_id = :submission_id
    """)

_SELECT_DOCUMENTS_FOR_SUBMISSION = text("""
    SELECT document_id, original_filename, document_type, extraction_error, uploaded_at,
           file_size_bytes
    FROM student_submission_documents
    WHERE submission_id = :submission_id
    ORDER BY uploaded_at
    """)

_SELECT_RECOMMENDATIONS_FOR_SUBMISSION = text("""
    SELECT master_university_id FROM student_submission_recommendations
    WHERE submission_id = :submission_id
    ORDER BY rank
    """)

# Phase 4 (CRM API): scoped down to one submission_id, oldest first --
# same underlying table as _SELECT_RECORDS_LIST below, just filtered
# instead of joined across every record.
_SELECT_AI_RESPONSES_FOR_SUBMISSION = text("""
    SELECT id AS ai_response_id, response_json, review_status, created_at
    FROM student_submission_ai_responses
    WHERE submission_id = :submission_id
    ORDER BY created_at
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

# Admin record-visibility Phase 2: one row per real AI response (not per
# record) -- see RecordListItem's own docstring for why.
_SELECT_RECORDS_LIST = text("""
    SELECT ai.id AS ai_response_id, ai.submission_id, ai.response_json, ai.review_status,
           ai.created_at, c.name, c.email,
           s.previous_major, s.desired_degree_level, s.desired_course
    FROM student_submission_ai_responses ai
    JOIN student_submissions s ON s.submission_id = ai.submission_id
    JOIN student_submission_contacts c ON c.submission_id = ai.submission_id
    ORDER BY ai.created_at DESC
    """)

# Feature 2 (2026-08-01): one row per STUDENT, not per AI response --
# LEFT JOIN LATERAL so a submission with zero stored AI responses still
# appears (real lead, just nothing to suggest yet), and only the single
# most recent response (if more than one real retry exists) is consulted.
_SELECT_LEADS_LIST = text("""
    SELECT s.submission_id, c.name, c.email, c.phone, s.priority, s.created_at,
           ai.review_status, ai.response_json,
           COALESCE(doc_count.document_count, 0) AS document_count
    FROM student_submissions s
    JOIN student_submission_contacts c ON c.submission_id = s.submission_id
    LEFT JOIN LATERAL (
        SELECT review_status, response_json
        FROM student_submission_ai_responses
        WHERE submission_id = s.submission_id
        ORDER BY created_at DESC
        LIMIT 1
    ) ai ON true
    LEFT JOIN LATERAL (
        SELECT count(*) AS document_count
        FROM student_submission_documents
        WHERE submission_id = s.submission_id
    ) doc_count ON true
    ORDER BY s.created_at DESC
    """)

_UPDATE_AI_RESPONSE_REVIEW_STATUS = text("""
    UPDATE student_submission_ai_responses SET review_status = :review_status
    WHERE id = :ai_response_id
    RETURNING id, submission_id, review_status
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

        storage_path = await _upload_document(settings, filename, data)
        document_records.append(
            {
                "document_id": document_id,
                "original_filename": filename,
                "storage_path": storage_path,
                "document_type": document_type,
                "extraction_error": extraction_error,
                "file_size_bytes": len(data),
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


# ── email-OTP unlock (Sprint 8/9.x): public, unauthenticated, same trust
# boundary as review_submission above -- the same browser session
# continuing its own just-created submission ──────────────────


async def get_contact_email(engine: AsyncEngine, submission_id: str) -> str:
    """The resend-otp endpoint's own source of truth for where to send --
    always the row currently on file, never a value the caller passes in
    directly (see _UPDATE_CONTACT_EMAIL's own comment)."""
    async with engine.connect() as conn:
        contact = (
            await conn.execute(_SELECT_CONTACT_FOR_REVIEW, {"submission_id": submission_id})
        ).first()
    if contact is None:
        raise SubmissionNotFoundError(submission_id)
    return contact.email


async def update_contact_email(engine: AsyncEngine, submission_id: str, email: str) -> None:
    """The widget's email-change flow: an instant DB update, nothing else --
    the route handler is what also invalidates any in-flight OTP code and
    dispatches a fresh one to the new address (app/services/otp.py has no
    knowledge of Postgres, this function has no knowledge of OTP)."""
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _UPDATE_CONTACT_EMAIL, {"submission_id": submission_id, "email": email}
            )
        ).first()
    if row is None:
        raise SubmissionNotFoundError(submission_id)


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
        ai_response_rows = (
            await conn.execute(
                _SELECT_AI_RESPONSES_FOR_SUBMISSION, {"submission_id": submission_id}
            )
        ).all()

    data = dict(row)
    return SubmissionDetail(
        **data,
        recommended_university_ids=[r.master_university_id for r in rec_rows],
        documents=[SubmissionDocumentInfo(**dict(d._mapping)) for d in doc_rows],
        ai_responses=[
            SubmissionAiResponseDetail(
                ai_response_id=r.ai_response_id,
                created_at=r.created_at,
                review_status=r.review_status,
                review_status_label=review_status_label(r.review_status),
                path=r.response_json.get("path", "unknown"),
                path_label=path_label(r.response_json.get("path", "unknown")),
                opening_message=r.response_json.get("opening_message"),
                closing_advice=r.response_json.get("closing_advice"),
                improvement_advice=r.response_json.get("improvement_advice"),
                data_quality_note=r.response_json.get("data_quality_note"),
                ranked_candidates=_parse_ranked_candidates(r.response_json),
            )
            for r in ai_response_rows
        ],
    )


async def list_submissions(engine: AsyncEngine) -> list[SubmissionSummary]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_SUBMISSIONS_LIST)).all()
    return [SubmissionSummary(**dict(r._mapping)) for r in rows]


@dataclass
class SubmissionDocumentLocation:
    """Exactly one of (redirect_url) or (data + media_type) is set --
    redirect_url for a real r2:// row (the caller issues a real redirect
    to R2 directly, not a proxy), data+media_type for a legacy local://
    row (streamed the same way this endpoint always has, dual-read, no
    forced backfill of files uploaded before the 2026-08-06 R2 switch)."""

    filename: str
    redirect_url: str | None = None
    data: bytes | None = None
    media_type: str | None = None


async def get_submission_document_location(
    engine: AsyncEngine, settings: Settings, submission_id: str, document_id: str
) -> SubmissionDocumentLocation:
    """Real finding (2026-07-31): most historical student-submission
    documents' physical local-disk files were no longer present on the
    real dev disk at that time (199/212 real rows, confirmed via a real
    directory listing) -- only the row survived. `load_pdf_bytes` raises a
    raw FileNotFoundError in that case, which would otherwise 500 both this
    function's real callers (crm_get_document, admin_get_document) instead
    of a clean 404 -- translated into the same DocumentNotFoundError the
    missing-row case already uses, with an accurate detail message. R2
    rows (2026-08-06 on) don't have this failure mode at all -- resolving
    r2:// is a pure string operation (resolve_r2_url), no filesystem call
    that could 404 on a missing file."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                _SELECT_DOCUMENT_FOR_DOWNLOAD,
                {"submission_id": submission_id, "document_id": document_id},
            )
        ).first()
    if row is None:
        raise DocumentNotFoundError(document_id)
    if row.storage_path.startswith("r2://"):
        return SubmissionDocumentLocation(
            filename=row.original_filename,
            redirect_url=resolve_r2_url(settings, row.storage_path),
        )
    try:
        data = await load_pdf_bytes(settings, row.storage_path)
    except FileNotFoundError as exc:
        raise DocumentNotFoundError(
            document_id,
            detail=f"document {document_id!r} exists but its original file is no longer available",
        ) from exc
    media_type = mimetypes.guess_type(row.original_filename)[0] or "application/octet-stream"
    return SubmissionDocumentLocation(
        filename=row.original_filename, data=data, media_type=media_type
    )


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


async def persist_ai_response(engine: AsyncEngine, submission_id: str, response_json: str) -> None:
    """response_json is an already-serialized JSON string (e.g.
    MatchResult.model_dump_json()) -- this function deliberately doesn't
    import or know about MatchResult's shape, keeping matching.py/
    matching_reasoning.py completely decoupled from (and untouched by)
    this persistence concern. Never raises -- see this section's own
    docstring above for why."""
    try:
        async with engine.begin() as conn:
            await conn.execute(
                _INSERT_AI_RESPONSE,
                {"submission_id": submission_id, "response_json": response_json},
            )
    except Exception as exc:
        logger.warning(
            "AI-response persistence failed for submission %r (%s: %s) -- "
            "the student's response was unaffected, this recommendation is simply not saved",
            submission_id,
            type(exc).__name__,
            exc,
        )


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


# ── admin record-visibility Phase 2: records list + per-recommendation
# approve/flag ─────────────────────────────────────────────


def _parse_ranked_candidates(response: dict[str, Any]) -> list[RecordCandidateSummary]:
    # response_json comes back from asyncpg already parsed into a plain
    # dict (real-confirmed elsewhere in this codebase's smoke tests) --
    # no json.loads needed. Shared by _record_from_row (list_records) and
    # get_submission's own ai_responses field (Phase 4) so both read
    # paths parse the same real JSON shape identically.
    result = []
    for c in response.get("ranked_candidates", []):
        # real bug fix (2026-08-02): response_json stored before `source`
        # existed has no such key at all -- alumni_id is still the real,
        # correct signal for THOSE old rows (the approved-corpus tier
        # didn't exist yet, so "not alumni" only ever meant "fallback"
        # back then). A response stored AFTER this field shipped always
        # has a real source value; this default never overrides one.
        source = c.get("source") or ("alumni" if c.get("alumni_id") else "fallback")
        result.append(
            RecordCandidateSummary(
                university_name=c.get("university_name", ""),
                meets_threshold=c.get("meets_threshold", False),
                confidence_label=candidate_confidence_label(c.get("meets_threshold", False)),
                rank=c.get("rank", 0),
                justification=c.get("justification", ""),
                alumni_id=c.get("alumni_id"),
                source=source,
                source_label=candidate_source_label(source),
            )
        )
    return result


def _record_from_row(row: Any) -> RecordListItem:
    response = row.response_json
    path = response.get("path", "unknown")
    return RecordListItem(
        ai_response_id=row.ai_response_id,
        submission_id=row.submission_id,
        name=row.name,
        email=row.email,
        previous_major=row.previous_major,
        desired_degree_level=row.desired_degree_level,
        desired_course=row.desired_course,
        created_at=row.created_at,
        review_status=row.review_status,
        review_status_label=review_status_label(row.review_status),
        path=path,
        path_label=path_label(path),
        opening_message=response.get("opening_message"),
        closing_advice=response.get("closing_advice"),
        improvement_advice=response.get("improvement_advice"),
        data_quality_note=response.get("data_quality_note"),
        ranked_candidates=_parse_ranked_candidates(response),
    )


async def list_records(engine: AsyncEngine) -> list[RecordListItem]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_RECORDS_LIST)).all()
    return [_record_from_row(r) for r in rows]


def _lead_from_row(row: Any) -> LeadListItem:
    # response_json is None when this submission has no stored AI response
    # at all yet -- "No suggestion" on the frontend, same as a real
    # response with an empty ranked_candidates list (see LeadListItem's
    # own docstring for why both cases are treated identically here).
    names = (
        [c.get("university_name", "") for c in row.response_json.get("ranked_candidates", [])]
        if row.response_json is not None
        else []
    )
    return LeadListItem(
        submission_id=row.submission_id,
        name=row.name,
        email=row.email,
        phone=row.phone,
        review_status=row.review_status,
        review_status_label=review_status_label(row.review_status),
        priority=row.priority,
        priority_label=priority_label(row.priority),
        created_at=row.created_at,
        suggested_universities=names,
        document_count=row.document_count,
    )


async def list_leads(engine: AsyncEngine) -> list[LeadListItem]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_LEADS_LIST)).all()
    return [_lead_from_row(r) for r in rows]


async def set_ai_response_review_status(
    engine: AsyncEngine, ai_response_id: int, review_status: str
) -> ReviewAiResponseResponse:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _UPDATE_AI_RESPONSE_REVIEW_STATUS,
                {"ai_response_id": ai_response_id, "review_status": review_status},
            )
        ).first()
    if row is None:
        raise AiResponseNotFoundError(ai_response_id)
    return ReviewAiResponseResponse(
        ai_response_id=row.id,
        submission_id=row.submission_id,
        review_status=row.review_status,
        review_status_label=review_status_label(row.review_status),
    )
