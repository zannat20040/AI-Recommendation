"""CRM/admin reads and admin-only actions for the student document-upload
pipeline: full submission detail, submission list, document download
resolution, admin lead-visibility (records/leads lists), and per-AI-response
review (approve/flag). Distinct trust boundary from
app/services/student_submissions.py's core pipeline (submit_documents/
review_submission, public+unauthenticated) and
app/services/student_submission_contact.py (the contact-email flow, used
by both the report-request flow and, formerly, OTP) -- every function
here is reached only via crm_router/submissions_router's shared-secret
gate or admin_submissions_router's per-user RBAC
(app/api/routes/student_submissions.py)."""

import csv
import io
import logging
import mimetypes
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.display_labels import (
    candidate_confidence_label,
    candidate_source_label,
    path_label,
    priority_label,
    review_status_label,
)
from app.services.file_storage import resolve_crm_url, resolve_r2_url
from app.services.matching import MatchResult
from app.services.pdf_sources import load_pdf_bytes
from app.services.student_submissions import SubmissionNotFoundError

logger = logging.getLogger(__name__)


class DocumentNotFoundError(Exception):
    def __init__(self, document_id: str, detail: str | None = None) -> None:
        super().__init__(detail or f"document {document_id!r} does not exist for this submission")
        self.document_id = document_id


class AiResponseNotFoundError(Exception):
    def __init__(self, ai_response_id: int) -> None:
        super().__init__(f"AI response {ai_response_id} does not exist")
        self.ai_response_id = ai_response_id


class CandidateNotFoundError(Exception):
    def __init__(self, ai_response_id: int, master_university_id: str) -> None:
        super().__init__(
            f"university {master_university_id!r} is not one of AI response "
            f"{ai_response_id}'s ranked candidates"
        )
        self.ai_response_id = ai_response_id
        self.master_university_id = master_university_id


class SubmissionDocumentInfo(BaseModel):
    document_id: str
    original_filename: str
    document_type: str | None
    extraction_error: str | None
    uploaded_at: datetime
    file_size_bytes: int | None  # migration b3d9f27a5e61; NULL for pre-migration documents


class RecordCandidateSummary(BaseModel):
    """List-view slice of RankedCandidate (matching_ranking.py) -- just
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
    _parse_ranked_candidates' own comment for why that default is safe.

    master_university_id/review_status/review_status_label (2026-08-16,
    per-university approve/flag): master_university_id is what the review
    action is actually keyed on (ai_response_candidate_reviews' composite
    key) -- included here so the frontend can send it back on Approve/Flag
    without re-deriving it. review_status is None (Unreviewed) when no row
    exists yet for this (ai_response_id, master_university_id) pair, same
    "absence = default" convention as the table itself."""

    university_name: str
    meets_threshold: bool
    confidence_label: str
    rank: int
    justification: str
    alumni_id: str | None = None
    source: str = "fallback"
    source_label: str = "Based on matching the student's profile against university data"
    master_university_id: str | None = None
    review_status: str | None = None
    review_status_label: str = "Unreviewed"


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


class LeadTabCounts(BaseModel):
    """Per-tab counts under the page's NON-tab filters (priority/date/search),
    so a tab's number answers "how many rows would this tab show right now"."""

    all: int
    unreviewed: int
    approved: int
    flagged: int


class LeadStats(BaseModel):
    """Whole-table headline numbers -- never affected by any filter."""

    total: int
    unreviewed: int
    high_priority: int
    flagged: int
    approved: int


class LeadListPage(BaseModel):
    """One server-side page of the Leads list (newest first by default), plus
    the counts the page used to compute in the browser from the full list."""

    items: list[LeadListItem]
    page: int
    page_size: int
    total: int  # rows matching the active tab + filters (what is being paged)
    total_pages: int
    tab_counts: LeadTabCounts
    stats: LeadStats


class RecordTabCounts(BaseModel):
    """ "all" counts RECORDS (rows); the other three count individual
    RECOMMENDATIONS (candidates) across every record -- the same mixed unit
    the Records page's tabs have always shown. Never narrowed by search."""

    all: int
    unreviewed: int
    approved: int
    flagged: int


class RecordListPage(BaseModel):
    """One server-side page of the Records list, newest first."""

    items: list[RecordListItem]
    page: int
    page_size: int
    total: int  # records matching the active tab + search (what is being paged)
    total_pages: int
    tab_counts: RecordTabCounts


class ReviewCandidateRequest(BaseModel):
    review_status: Literal["approved", "flagged"]


class CandidateReviewResponse(BaseModel):
    ai_response_id: int
    master_university_id: str
    review_status: str
    review_status_label: str


# ── SQL ───────────────────────────────────────────────────

# Admin lead-visibility Phase 1 (migration c7f1a94e2b83): one row per real
# AI response, never overwritten -- see that migration's own docstring for
# why this is a separate table from student_submission_recommendations.
_INSERT_AI_RESPONSE = text("""
    INSERT INTO student_submission_ai_responses (submission_id, response_json)
    VALUES (:submission_id, CAST(:response_json AS JSONB))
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
# instead of joined across every record. 2026-08-16: review_status is no
# longer selected here -- it's a deprecated, no-longer-written column;
# get_submission() derives the real status per response from
# ai_response_candidate_reviews instead, same as _record_from_row.
_SELECT_AI_RESPONSES_FOR_SUBMISSION = text("""
    SELECT id AS ai_response_id, response_json, created_at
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
# record) -- see RecordListItem's own docstring for why. Per-candidate
# review_status is NOT joined here -- fetched separately in one batch query
# (_SELECT_CANDIDATE_REVIEWS_FOR_RESPONSES) and merged in Python, simpler
# and more robust than a jsonb_array_elements join against every response's
# own candidate list just to attach a status per element.
_SELECT_RECORDS_LIST = text("""
    SELECT ai.id AS ai_response_id, ai.submission_id, ai.response_json,
           ai.created_at, c.name, c.email,
           s.previous_major, s.desired_degree_level, s.desired_course
    FROM student_submission_ai_responses ai
    JOIN student_submissions s ON s.submission_id = ai.submission_id
    JOIN student_submission_contacts c ON c.submission_id = ai.submission_id
    ORDER BY ai.created_at DESC
    """)

# Per-university approve/flag (2026-08-16): batch-fetch every candidate
# review row for a set of ai_response_ids in one round trip -- merged in
# Python against each response's own ranked_candidates by master_university_id.
_SELECT_CANDIDATE_REVIEWS_FOR_RESPONSES = text("""
    SELECT ai_response_id, master_university_id, review_status
    FROM ai_response_candidate_reviews
    WHERE ai_response_id = ANY(:ai_response_ids)
    """)

# The derived priority-rule status for one ai_response's full candidate set:
# ANY flagged -> 'flagged'; else, only if there's at least one real candidate
# AND all of them are approved -> 'approved'; otherwise NULL (unreviewed).
# The COUNT(elem) > 0 guard matters: bool_and() over zero rows returns NULL,
# not TRUE, so a genuine no-match response (empty ranked_candidates) must be
# excluded from the "all approved" branch explicitly, or it would silently
# misreport as approved. LEFT JOIN LATERAL (not a plain/CROSS join) on both
# jsonb_array_elements and the review table, so a response with a real but
# entirely unreviewed candidate set still produces exactly one grouped row.
_DERIVED_CANDIDATE_STATUS_CASE = """
    CASE
      WHEN bool_or(rc.review_status = 'flagged') THEN 'flagged'
      WHEN COUNT(elem) > 0 AND bool_and(rc.review_status = 'approved') THEN 'approved'
      ELSE NULL
    END
    """

# Feature 2 (2026-08-01): one row per STUDENT, not per AI response --
# LEFT JOIN LATERAL so a submission with zero stored AI responses still
# appears (real lead, just nothing to suggest yet), and only the single
# most recent response (if more than one real retry exists) is consulted.
# 2026-08-16: review_status is now the DERIVED priority-rule status over
# that response's own candidates (see _DERIVED_CANDIDATE_STATUS_CASE),
# not a single stored column -- LeadListItem's shape is unchanged, only
# what populates it changed.
_SELECT_LEADS_LIST = text(f"""
    SELECT s.submission_id, c.name, c.email, c.phone, s.priority, s.created_at,
           latest.derived_status AS review_status, latest.response_json,
           COALESCE(doc_count.document_count, 0) AS document_count
    FROM student_submissions s
    JOIN student_submission_contacts c ON c.submission_id = s.submission_id
    LEFT JOIN LATERAL (
        SELECT ai.response_json, {_DERIVED_CANDIDATE_STATUS_CASE} AS derived_status
        FROM student_submission_ai_responses ai
        LEFT JOIN LATERAL
            jsonb_array_elements(ai.response_json->'ranked_candidates') AS elem
            ON true
        LEFT JOIN ai_response_candidate_reviews rc
          ON rc.ai_response_id = ai.id
          AND rc.master_university_id = elem->>'master_university_id'
        WHERE ai.submission_id = s.submission_id
        GROUP BY ai.id
        ORDER BY ai.created_at DESC
        LIMIT 1
    ) latest ON true
    LEFT JOIN LATERAL (
        SELECT count(*) AS document_count
        FROM student_submission_documents
        WHERE submission_id = s.submission_id
    ) doc_count ON true
    ORDER BY s.created_at DESC
    """)

# Per-university approve/flag: fetch just enough to validate that
# master_university_id is a real member of THIS response's own
# ranked_candidates before ever writing a review row for it.
_SELECT_RESPONSE_FOR_CANDIDATE_CHECK = text("""
    SELECT id, response_json FROM student_submission_ai_responses WHERE id = :ai_response_id
    """)

# Same ON CONFLICT DO UPDATE shape as approved_corpus.py's own
# _UPSERT_APPROVED_RECOMMENDATION -- re-reviewing (approved -> flagged or
# back) updates the existing row in place rather than erroring or
# duplicating.
_UPSERT_CANDIDATE_REVIEW = text("""
    INSERT INTO ai_response_candidate_reviews (ai_response_id, master_university_id, review_status)
    VALUES (:ai_response_id, :master_university_id, :review_status)
    ON CONFLICT (ai_response_id, master_university_id) DO UPDATE SET
        review_status = EXCLUDED.review_status,
        reviewed_at = CURRENT_TIMESTAMP
    RETURNING ai_response_id, master_university_id, review_status
    """)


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
        ai_response_ids = [r.ai_response_id for r in ai_response_rows]
        review_rows = (
            (
                await conn.execute(
                    _SELECT_CANDIDATE_REVIEWS_FOR_RESPONSES,
                    {"ai_response_ids": ai_response_ids},
                )
            ).all()
            if ai_response_ids
            else []
        )

    reviews_by_response: dict[int, dict[str, str]] = {}
    for r in review_rows:
        reviews_by_response.setdefault(r.ai_response_id, {})[
            r.master_university_id
        ] = r.review_status

    data = dict(row)
    ai_responses = []
    for r in ai_response_rows:
        candidates = _parse_ranked_candidates(
            r.response_json, reviews_by_response.get(r.ai_response_id, {})
        )
        # Same derived-priority-rule status _record_from_row computes for
        # Records -- this endpoint's review_status/review_status_label were
        # previously read straight off the now-deprecated whole-response
        # column, which stops being written to at all after 2026-08-16.
        derived_status = _derive_priority_status([c.review_status for c in candidates])
        ai_responses.append(
            SubmissionAiResponseDetail(
                ai_response_id=r.ai_response_id,
                created_at=r.created_at,
                review_status=derived_status,
                review_status_label=review_status_label(derived_status),
                path=r.response_json.get("path", "unknown"),
                path_label=path_label(r.response_json.get("path", "unknown")),
                opening_message=r.response_json.get("opening_message"),
                closing_advice=r.response_json.get("closing_advice"),
                improvement_advice=r.response_json.get("improvement_advice"),
                data_quality_note=r.response_json.get("data_quality_note"),
                ranked_candidates=candidates,
            )
        )
    return SubmissionDetail(
        **data,
        recommended_university_ids=[r.master_university_id for r in rec_rows],
        documents=[SubmissionDocumentInfo(**dict(d._mapping)) for d in doc_rows],
        ai_responses=ai_responses,
    )


async def list_submissions(engine: AsyncEngine) -> list[SubmissionSummary]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_SUBMISSIONS_LIST)).all()
    return [SubmissionSummary(**dict(r._mapping)) for r in rows]


@dataclass
class SubmissionDocumentLocation:
    """Exactly one of (redirect_url) or (data + media_type) is set --
    redirect_url for a real r2:// row (the caller issues a real redirect
    to R2 directly, not a proxy), data+media_type for a crm:// row (proxied
    -- the CRM gives us no per-object Content-Disposition control, so this
    backend fetches the bytes itself and serves them under the real
    original_filename, same as the legacy local:// row handling below) or
    a legacy local:// row (streamed the same way this endpoint always has,
    dual-read, no forced backfill of files uploaded before the 2026-08-06
    R2 switch)."""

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
    if row.storage_path.startswith("crm://"):
        url = resolve_crm_url(row.storage_path)
        media_type = mimetypes.guess_type(row.original_filename)[0] or "application/octet-stream"
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(url, timeout=30)
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise DocumentNotFoundError(
                document_id,
                detail=f"document {document_id!r} exists but could not be fetched from the CRM",
            ) from exc
        return SubmissionDocumentLocation(
            filename=row.original_filename, data=resp.content, media_type=media_type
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


async def persist_ai_response(engine: AsyncEngine, submission_id: str, response_json: str) -> None:
    """response_json is an already-serialized JSON string (e.g.
    MatchResult.model_dump_json()) -- this function deliberately doesn't
    import or know about MatchResult's shape, keeping matching.py/
    matching_ranking.py completely decoupled from (and untouched by)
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


_SELECT_LATEST_AI_RESPONSE = text("""
    SELECT response_json FROM student_submission_ai_responses
    WHERE submission_id = :submission_id
    ORDER BY created_at DESC
    LIMIT 1
    """)


async def get_latest_ai_response(engine: AsyncEngine, submission_id: str) -> MatchResult | None:
    """The read-side counterpart to persist_ai_response -- the full-depth
    result the report-generation flow (report_delivery.py,
    GET /widget/reports/{token}) renders a PDF from, with no recomputation
    needed (/matching/search persists the full, un-redacted MatchResult
    unconditionally, regardless of the shallow depth its own HTTP response
    shows). None when no AI response row exists yet for this submission.

    model_validate (not model_validate_json): response_json is a JSONB
    column, and asyncpg/SQLAlchemy already deserializes it into a native
    Python dict by the time it reaches this row object -- confirmed by
    every other real reader of this same column in this file (e.g.
    r.response_json.get("path", ...) a few functions above), and by a
    real pydantic.ValidationError hit live during manual verification
    ("JSON input should be string, bytes or bytearray") when this
    function first tried model_validate_json on it."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(_SELECT_LATEST_AI_RESPONSE, {"submission_id": submission_id})
        ).first()
    if row is None:
        return None
    return MatchResult.model_validate(row.response_json)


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


def _derive_priority_status(candidate_statuses: list[str | None]) -> str | None:
    """The shared priority rule for a whole response's derived status, from
    its individual candidates: ANY flagged -> 'flagged'; else, only when
    there's at least one real candidate AND every one of them is approved
    -> 'approved'; otherwise None (unreviewed). A response with zero
    candidates (a genuine no-match) is never 'approved' -- there's nothing
    to have approved. Used identically by Records (per-row derived status,
    computed in Python here) and mirrored in SQL by
    _DERIVED_CANDIDATE_STATUS_CASE for Leads/CSV export, which can't use
    this Python helper directly since they never materialize a full
    RecordListItem per response."""
    if any(status == "flagged" for status in candidate_statuses):
        return "flagged"
    if candidate_statuses and all(status == "approved" for status in candidate_statuses):
        return "approved"
    return None


def _parse_ranked_candidates(
    response: dict[str, Any], candidate_reviews: dict[str, str] | None = None
) -> list[RecordCandidateSummary]:
    # response_json comes back from asyncpg already parsed into a plain
    # dict (real-confirmed elsewhere in this codebase's smoke tests) --
    # no json.loads needed. Shared by _record_from_row (list_records) and
    # get_submission's own ai_responses field (Phase 4) so both read
    # paths parse the same real JSON shape identically.
    #
    # candidate_reviews (2026-08-16, per-university approve/flag): this
    # response's OWN ai_response_candidate_reviews rows, keyed by
    # master_university_id -- absence of a key means Unreviewed, same
    # "no row = default" convention as the table itself. None (the CSV
    # export path, which doesn't always look this up) means every
    # candidate renders as Unreviewed, which is a safe, honest default,
    # never a wrong-but-plausible-looking status.
    reviews = candidate_reviews or {}
    result = []
    for c in response.get("ranked_candidates", []):
        # real bug fix (2026-08-02): response_json stored before `source`
        # existed has no such key at all -- alumni_id is still the real,
        # correct signal for THOSE old rows (the approved-corpus tier
        # didn't exist yet, so "not alumni" only ever meant "fallback"
        # back then). A response stored AFTER this field shipped always
        # has a real source value; this default never overrides one.
        source = c.get("source") or ("alumni" if c.get("alumni_id") else "fallback")
        master_university_id = c.get("master_university_id")
        review_status = reviews.get(master_university_id) if master_university_id else None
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
                master_university_id=master_university_id,
                review_status=review_status,
                review_status_label=review_status_label(review_status),
            )
        )
    return result


def _record_from_row(row: Any, candidate_reviews: dict[str, str]) -> RecordListItem:
    response = row.response_json
    path = response.get("path", "unknown")
    candidates = _parse_ranked_candidates(response, candidate_reviews)
    # The response-level review_status is now a DERIVED aggregate over its
    # own candidates (same priority rule Leads/CSV export use), not a
    # stored column -- drives the collapsed row's badge and the tab-filter
    # membership; tab COUNTS are computed separately, per-candidate, by the
    # caller (records/page.tsx flattens ranked_candidates across every row).
    derived_status = _derive_priority_status([c.review_status for c in candidates])
    return RecordListItem(
        ai_response_id=row.ai_response_id,
        submission_id=row.submission_id,
        name=row.name,
        email=row.email,
        previous_major=row.previous_major,
        desired_degree_level=row.desired_degree_level,
        desired_course=row.desired_course,
        created_at=row.created_at,
        review_status=derived_status,
        review_status_label=review_status_label(derived_status),
        path=path,
        path_label=path_label(path),
        opening_message=response.get("opening_message"),
        closing_advice=response.get("closing_advice"),
        improvement_advice=response.get("improvement_advice"),
        data_quality_note=response.get("data_quality_note"),
        ranked_candidates=candidates,
    )


async def list_records(engine: AsyncEngine) -> list[RecordListItem]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_RECORDS_LIST)).all()
        ai_response_ids = [r.ai_response_id for r in rows]
        review_rows = (
            (
                await conn.execute(
                    _SELECT_CANDIDATE_REVIEWS_FOR_RESPONSES,
                    {"ai_response_ids": ai_response_ids},
                )
            ).all()
            if ai_response_ids
            else []
        )
    reviews_by_response: dict[int, dict[str, str]] = {}
    for r in review_rows:
        reviews_by_response.setdefault(r.ai_response_id, {})[
            r.master_university_id
        ] = r.review_status
    return [_record_from_row(r, reviews_by_response.get(r.ai_response_id, {})) for r in rows]


# ── Records list, server-side paged/filtered/counted (the Records page) ──
# One row per stored AI response. A record's status is derived from its own
# candidates' reviews with the same rule _derive_priority_status applies in
# Python: any flagged -> "flagged"; else only when EVERY candidate is
# approved -> "approved"; else unreviewed (NULL). Written with an explicit
# count of approved candidates rather than bool_and(), which silently skips
# unreviewed (NULL) candidates and would call a half-approved record approved.

_RECORD_CANDIDATES_JOIN = """
    LEFT JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(ai.response_json->'ranked_candidates') = 'array'
             THEN ai.response_json->'ranked_candidates' ELSE '[]'::jsonb END
    ) AS elem ON true
    LEFT JOIN ai_response_candidate_reviews rc
      ON rc.ai_response_id = ai.id
      AND rc.master_university_id = elem->>'master_university_id'
"""

_RECORDS_CTE = f"""
    WITH rec AS (
        SELECT ai.id AS ai_response_id, ai.submission_id, ai.response_json, ai.created_at,
               c.name, c.email, s.previous_major, s.desired_degree_level, s.desired_course,
               CASE
                 WHEN bool_or(rc.review_status = 'flagged') THEN 'flagged'
                 WHEN COUNT(elem) > 0
                      AND COUNT(*) FILTER (WHERE rc.review_status = 'approved') = COUNT(elem)
                   THEN 'approved'
                 ELSE NULL
               END AS derived_status
        FROM student_submission_ai_responses ai
        JOIN student_submissions s ON s.submission_id = ai.submission_id
        JOIN student_submission_contacts c ON c.submission_id = ai.submission_id
        {_RECORD_CANDIDATES_JOIN}
        GROUP BY ai.id, ai.submission_id, ai.response_json, ai.created_at,
                 c.name, c.email, s.previous_major, s.desired_degree_level, s.desired_course
    )
"""

_RECORDS_STATUS_LABEL_SQL = (
    "(CASE derived_status WHEN 'approved' THEN 'Approved' "
    "WHEN 'flagged' THEN 'Flagged' ELSE 'Unreviewed' END)"
)


def _select_records_page(where_clause: str) -> Any:
    return text(_RECORDS_CTE + f"""
        SELECT ai_response_id, submission_id, response_json, created_at, name, email,
               previous_major, desired_degree_level, desired_course
        FROM rec
        WHERE {where_clause}
        ORDER BY created_at DESC, ai_response_id DESC
        LIMIT :limit OFFSET :offset
        """)


# Per-candidate tab counts -- over every record, ignoring tab and search.
_SELECT_RECORD_CANDIDATE_COUNTS = text("""
    SELECT (SELECT count(*)
            FROM student_submission_ai_responses ai
            JOIN student_submissions s ON s.submission_id = ai.submission_id
            JOIN student_submission_contacts c ON c.submission_id = ai.submission_id)
               AS records,
           count(*) FILTER (WHERE rc.review_status IS NULL) AS unreviewed,
           count(*) FILTER (WHERE rc.review_status = 'approved') AS approved,
           count(*) FILTER (WHERE rc.review_status = 'flagged') AS flagged
    FROM student_submission_ai_responses ai
    JOIN student_submissions s ON s.submission_id = ai.submission_id
    JOIN student_submission_contacts c ON c.submission_id = ai.submission_id
    JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(ai.response_json->'ranked_candidates') = 'array'
             THEN ai.response_json->'ranked_candidates' ELSE '[]'::jsonb END
    ) AS elem ON true
    LEFT JOIN ai_response_candidate_reviews rc
      ON rc.ai_response_id = ai.id
      AND rc.master_university_id = elem->>'master_university_id'
    """)


def _records_filter(tab: str, search: str | None) -> tuple[str, dict[str, object]]:
    """Fixed, code-defined fragments only; every user VALUE is a bound
    parameter. tab is a Literal-validated allowlist value. The search matches
    the student's name OR the row's status label (so typing "flagged" finds
    flagged records), like the page's old in-browser search; LIKE wildcards in
    the user's text are escaped so "%" or "_" match literally."""
    predicates: list[str] = []
    params: dict[str, object] = {}
    if tab == "unreviewed":
        predicates.append("derived_status IS NULL")
    elif tab != "all":
        predicates.append("derived_status = :tab")
        params["tab"] = tab
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        predicates.append(
            f"(name ILIKE :search ESCAPE '\\' OR {_RECORDS_STATUS_LABEL_SQL} ILIKE :search "
            "ESCAPE '\\')"
        )
        params["search"] = f"%{escaped}%"
    return (" AND ".join(predicates) if predicates else "true"), params


async def list_records_page(
    engine: AsyncEngine, *, page: int, page_size: int, tab: str, search: str | None
) -> RecordListPage:
    """tab is validated against a fixed allowlist by the route layer. A page
    past the end is clamped to the last real page."""
    where_clause, params = _records_filter(tab, search)
    async with engine.connect() as conn:
        counts = (await conn.execute(_SELECT_RECORD_CANDIDATE_COUNTS)).one()
        tab_counts = RecordTabCounts(
            all=counts.records,
            unreviewed=counts.unreviewed,
            approved=counts.approved,
            flagged=counts.flagged,
        )
        matching = (
            await conn.execute(
                text(_RECORDS_CTE + f"SELECT count(*) AS n FROM rec WHERE {where_clause}"),
                params,
            )
        ).scalar_one()
        total_pages = max(1, -(-matching // page_size))
        page = min(page, total_pages)
        rows = (
            await conn.execute(
                _select_records_page(where_clause),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            )
        ).all()
        ai_response_ids = [r.ai_response_id for r in rows]
        review_rows = (
            (
                await conn.execute(
                    _SELECT_CANDIDATE_REVIEWS_FOR_RESPONSES,
                    {"ai_response_ids": ai_response_ids},
                )
            ).all()
            if ai_response_ids
            else []
        )
    reviews_by_response: dict[int, dict[str, str]] = {}
    for r in review_rows:
        reviews_by_response.setdefault(r.ai_response_id, {})[
            r.master_university_id
        ] = r.review_status
    return RecordListPage(
        items=[_record_from_row(r, reviews_by_response.get(r.ai_response_id, {})) for r in rows],
        page=page,
        page_size=page_size,
        total=matching,
        total_pages=total_pages,
        tab_counts=tab_counts,
    )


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


# ── Leads list, server-side paged/filtered/counted (the Leads page) ──
# Same joins as _SELECT_LEADS_LIST above (left untouched), with the WHERE,
# ORDER BY and LIMIT/OFFSET assembled from fixed, code-defined fragments --
# every user VALUE is a bound parameter, and sort comes from an allowlist.

_LEADS_LATEST_JOIN = f"""
    FROM student_submissions s
    JOIN student_submission_contacts c ON c.submission_id = s.submission_id
    LEFT JOIN LATERAL (
        SELECT ai.response_json, {_DERIVED_CANDIDATE_STATUS_CASE} AS derived_status
        FROM student_submission_ai_responses ai
        LEFT JOIN LATERAL
            jsonb_array_elements(ai.response_json->'ranked_candidates') AS elem
            ON true
        LEFT JOIN ai_response_candidate_reviews rc
          ON rc.ai_response_id = ai.id
          AND rc.master_university_id = elem->>'master_university_id'
        WHERE ai.submission_id = s.submission_id
        GROUP BY ai.id
        ORDER BY ai.created_at DESC
        LIMIT 1
    ) latest ON true
"""

_LEADS_PAGE_ORDER = {
    # submission_id is a unique tiebreaker so rows never repeat or skip
    # across pages when created_at ties.
    "created_at": "s.created_at DESC, s.submission_id DESC",
    # "high" first, "low"/null together second -- same two tiers as the page's
    # priorityInfo(), then newest first inside a tier.
    "priority": (
        "(CASE WHEN s.priority = 'high' THEN 0 ELSE 1 END), "
        "s.created_at DESC, s.submission_id DESC"
    ),
}


def _select_leads_page(where_clause: str, order_by: str) -> Any:
    return text(f"""
        SELECT s.submission_id, c.name, c.email, c.phone, s.priority, s.created_at,
               latest.derived_status AS review_status, latest.response_json,
               COALESCE(doc_count.document_count, 0) AS document_count
        {_LEADS_LATEST_JOIN}
        LEFT JOIN LATERAL (
            SELECT count(*) AS document_count
            FROM student_submission_documents
            WHERE submission_id = s.submission_id
        ) doc_count ON true
        WHERE {where_clause}
        ORDER BY {order_by}
        LIMIT :limit OFFSET :offset
        """)


def _select_leads_counts(non_tab_where: str) -> Any:
    # One pass over the table: the stat_* columns ignore every filter; the
    # tab_* columns apply only the non-tab filters (priority/date/search).
    return text(f"""
        SELECT count(*) AS stat_total,
               count(*) FILTER (WHERE latest.derived_status IS NULL) AS stat_unreviewed,
               count(*) FILTER (WHERE s.priority = 'high') AS stat_high_priority,
               count(*) FILTER (WHERE latest.derived_status = 'flagged') AS stat_flagged,
               count(*) FILTER (WHERE latest.derived_status = 'approved') AS stat_approved,
               count(*) FILTER (WHERE {non_tab_where}) AS tab_all,
               count(*) FILTER (
                   WHERE {non_tab_where} AND latest.derived_status IS NULL
               ) AS tab_unreviewed,
               count(*) FILTER (
                   WHERE {non_tab_where} AND latest.derived_status = 'approved'
               ) AS tab_approved,
               count(*) FILTER (
                   WHERE {non_tab_where} AND latest.derived_status = 'flagged'
               ) AS tab_flagged
        {_LEADS_LATEST_JOIN}
        """)


async def list_leads_page(
    engine: AsyncEngine,
    *,
    page: int,
    page_size: int,
    tab: str,
    priority: str,
    sort: str,
    date_from: str | None,
    date_to: str | None,
    search: str | None,
) -> LeadListPage:
    """tab/priority/sort are validated against fixed allowlists by the route
    layer (Literal types) before this is called. A page past the end is
    clamped to the last real page rather than returning an empty list."""
    where_clause, params = _leads_export_filter(tab, priority, date_from, date_to, search)
    non_tab_where, non_tab_params = _leads_export_filter(
        "all", priority, date_from, date_to, search
    )

    async with engine.connect() as conn:
        counts = (await conn.execute(_select_leads_counts(non_tab_where), non_tab_params)).one()
        tab_counts = LeadTabCounts(
            all=counts.tab_all,
            unreviewed=counts.tab_unreviewed,
            approved=counts.tab_approved,
            flagged=counts.tab_flagged,
        )
        total = getattr(tab_counts, tab)
        total_pages = max(1, -(-total // page_size))
        page = min(page, total_pages)
        rows = (
            await conn.execute(
                _select_leads_page(where_clause, _LEADS_PAGE_ORDER[sort]),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            )
        ).all()

    return LeadListPage(
        items=[_lead_from_row(r) for r in rows],
        page=page,
        page_size=page_size,
        total=total,
        total_pages=total_pages,
        tab_counts=tab_counts,
        stats=LeadStats(
            total=counts.stat_total,
            unreviewed=counts.stat_unreviewed,
            high_priority=counts.stat_high_priority,
            flagged=counts.stat_flagged,
            approved=counts.stat_approved,
        ),
    )


# ── admin leads CSV export -- full detail, server-side, filtered the same
# way the Leads page's own matchesTab()/matchesNonTabFilters() are ──

_LEADS_EXPORT_CSV_HEADERS = [
    "Name",
    "Email",
    "Phone",
    "Status",
    "Priority",
    "Created At",
    "Previous Major",
    "Previous Degree Level",
    "CGPA",
    "CGPA Scale",
    "Grade Descriptor",
    "English Test Type",
    "English Test Score",
    "Work Experience (Years)",
    "Publications Count",
    "Nationality",
    "Current Residence Country",
    "Budget (GBP)",
    "Preferred Countries",
    "Intake Preference",
    "Desired Degree Level",
    "Desired Course",
    "Scholarship Required",
    "MOI Accepted",
    "Visa Rejection History",
    "Consent to Contact",
    "Recommended Universities",
    "Recommendation Justifications",
    "Document Links",
]


def _leads_export_filter(
    tab: str,
    priority: str,
    date_from: str | None,
    date_to: str | None,
    search: str | None,
) -> tuple[str, dict[str, object]]:
    """Same shape as matching_filters.py's own predicate builders -- a list
    of fixed, code-defined SQL fragments assembled in Python based on which
    filters are actually active, real VALUES always bound as params, never
    string-interpolated. tab/priority are validated against a fixed
    allowlist by the route layer before this is ever called, so :tab is
    always one of the 4 real review_status-adjacent values, never raw
    user text."""
    predicates: list[str] = []
    params: dict[str, object] = {}

    if tab == "unreviewed":
        predicates.append("latest.derived_status IS NULL")
    elif tab != "all":
        predicates.append("latest.derived_status = :tab")
        params["tab"] = tab

    if priority == "high":
        predicates.append("s.priority = 'high'")
    elif priority == "low":
        # "low" = low OR unknown/null, the same single display tier the
        # frontend's own matchesNonTabFilters() and priorityInfo() use --
        # never a third "unknown" bucket.
        predicates.append("(s.priority IS NULL OR s.priority != 'high')")

    if date_from:
        predicates.append("s.created_at >= :date_from")
        # asyncpg requires a real datetime for timestamp comparison -- a
        # plain ISO string 500s here (real-confirmed, not a guess).
        params["date_from"] = datetime.fromisoformat(f"{date_from}T00:00:00")
    if date_to:
        predicates.append("s.created_at <= :date_to")
        params["date_to"] = datetime.fromisoformat(f"{date_to}T23:59:59.999000")

    if search:
        predicates.append(
            "(c.name ILIKE :search OR c.email ILIKE :search OR c.phone ILIKE :search)"
        )
        params["search"] = f"%{search}%"

    where_clause = " AND ".join(predicates) if predicates else "true"
    return where_clause, params


def _select_leads_export(where_clause: str) -> Any:
    # Same base join + LATERAL pattern as _SELECT_LEADS_LIST above, extended
    # with the full student_submissions profile columns (s.*, minus the ones
    # already named explicitly to avoid a duplicate-column error) and a
    # json_agg LATERAL for documents instead of just a count -- one round
    # trip regardless of how many leads match, same as the existing list
    # query already proves feasible. 2026-08-16: latest.ai_response_id is
    # also selected now, so export_leads_csv can batch-fetch this response's
    # own per-candidate review rows and enrich "Recommended Universities"
    # with each one's real status, not just the derived aggregate below.
    return text(f"""
        SELECT s.submission_id, c.name, c.email, c.phone, c.consent_to_contact,
               s.previous_major, s.previous_degree_level, s.cgpa, s.cgpa_scale,
               s.grade_descriptor, s.english_test_type, s.english_test_score,
               s.work_experience_years, s.publications_count, s.visa_rejection_history,
               s.moi_accepted, s.desired_degree_level, s.desired_course,
               s.budget_annual_gbp, s.preferred_countries, s.intake_preference,
               s.scholarship_required, s.nationality, s.current_residence_country,
               s.priority, s.created_at,
               latest.ai_response_id, latest.derived_status AS review_status, latest.response_json,
               COALESCE(docs.documents, '[]'::json) AS documents
        FROM student_submissions s
        JOIN student_submission_contacts c ON c.submission_id = s.submission_id
        LEFT JOIN LATERAL (
            SELECT ai.id AS ai_response_id, ai.response_json,
                   {_DERIVED_CANDIDATE_STATUS_CASE} AS derived_status
            FROM student_submission_ai_responses ai
            LEFT JOIN LATERAL
                jsonb_array_elements(ai.response_json->'ranked_candidates') AS elem
                ON true
            LEFT JOIN ai_response_candidate_reviews rc
              ON rc.ai_response_id = ai.id
              AND rc.master_university_id = elem->>'master_university_id'
            WHERE ai.submission_id = s.submission_id
            GROUP BY ai.id
            ORDER BY ai.created_at DESC
            LIMIT 1
        ) latest ON true
        LEFT JOIN LATERAL (
            SELECT json_agg(
                json_build_object('document_id', document_id) ORDER BY uploaded_at
            ) AS documents
            FROM student_submission_documents
            WHERE submission_id = s.submission_id
        ) docs ON true
        WHERE {where_clause}
        ORDER BY s.created_at DESC
        """)


def _na(value: Any) -> str:
    """The one shared "missing" placeholder for every column -- None and an
    empty list both mean "nothing recorded here", never a bare empty string
    (which would be indistinguishable from a real blank in a spreadsheet)."""
    if value is None or value == []:
        return "NA"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return "; ".join(str(v) for v in value)
    return str(value)


def _leads_export_row(
    row: Any, admin_panel_base_url: str, candidate_reviews: dict[str, str]
) -> list[str]:
    response = row.response_json or {}
    candidates = (
        _parse_ranked_candidates(response, candidate_reviews)
        if row.response_json is not None
        else []
    )
    documents = row.documents or []

    # "Status" (below) is the same derived aggregate Leads uses -- this
    # column is the per-university detail alongside it: each entry now
    # carries its own real review status, not just the whole-row aggregate.
    recommended = [
        f"{c.university_name} ({c.source_label}, "
        f"{'Strong Match' if c.meets_threshold else 'Other Option'}, {c.review_status_label})"
        for c in candidates
    ]
    justifications = [
        f"{c.university_name}: {c.justification}" for c in candidates if c.justification
    ]
    # Points at the ADMIN FRONTEND's own existing document-viewing proxy
    # (frontend/admin/src/app/api/submissions/[submissionId]/documents/
    # [documentId]/route.ts, already real and working), not the backend
    # directly -- the backend requires an X-Admin-Session header a browser
    # can never hold; the frontend proxy re-authenticates via the browser's
    # own cookie on click, same security property a leaked CSV link needs.
    doc_links = [
        f"{admin_panel_base_url}/api/submissions/{row.submission_id}/documents/{d['document_id']}"
        for d in documents
    ]

    return [
        _na(row.name),
        _na(row.email),
        _na(row.phone),
        _na(review_status_label(row.review_status)),
        _na(priority_label(row.priority)),
        _na(row.created_at.isoformat() if row.created_at else None),
        _na(row.previous_major),
        _na(row.previous_degree_level),
        _na(row.cgpa),
        _na(row.cgpa_scale),
        _na(row.grade_descriptor),
        _na(row.english_test_type),
        _na(row.english_test_score),
        _na(row.work_experience_years),
        _na(row.publications_count),
        _na(row.nationality),
        _na(row.current_residence_country),
        _na(row.budget_annual_gbp),
        _na(row.preferred_countries),
        _na(row.intake_preference),
        _na(row.desired_degree_level),
        _na(row.desired_course),
        _na(row.scholarship_required),
        _na(row.moi_accepted),
        _na(row.visa_rejection_history),
        _na(row.consent_to_contact),
        _na(recommended),
        _na(justifications),
        _na(doc_links),
    ]


async def export_leads_csv(
    engine: AsyncEngine,
    settings: Settings,
    *,
    tab: str,
    priority: str,
    date_from: str | None,
    date_to: str | None,
    search: str | None,
) -> str:
    where_clause, params = _leads_export_filter(tab, priority, date_from, date_to, search)
    async with engine.connect() as conn:
        rows = (await conn.execute(_select_leads_export(where_clause), params)).all()
        ai_response_ids = [r.ai_response_id for r in rows if r.ai_response_id is not None]
        review_rows = (
            (
                await conn.execute(
                    _SELECT_CANDIDATE_REVIEWS_FOR_RESPONSES,
                    {"ai_response_ids": ai_response_ids},
                )
            ).all()
            if ai_response_ids
            else []
        )
    reviews_by_response: dict[int, dict[str, str]] = {}
    for r in review_rows:
        reviews_by_response.setdefault(r.ai_response_id, {})[
            r.master_university_id
        ] = r.review_status

    admin_panel_base_url = settings.admin_panel_base_url.rstrip("/")
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_LEADS_EXPORT_CSV_HEADERS)
    for row in rows:
        candidate_reviews = reviews_by_response.get(row.ai_response_id, {})
        writer.writerow(_leads_export_row(row, admin_panel_base_url, candidate_reviews))
    return buffer.getvalue()


async def set_candidate_review_status(
    engine: AsyncEngine, ai_response_id: int, master_university_id: str, review_status: str
) -> CandidateReviewResponse:
    """Approve/flag ONE university within ONE stored response -- replaces
    the old whole-response set_ai_response_review_status. Validates
    master_university_id is a real member of this response's own
    ranked_candidates before ever writing a row for it (rejects a typo'd
    or unrelated id with CandidateNotFoundError rather than silently
    creating an orphaned review row nothing will ever display)."""
    async with engine.connect() as conn:
        response_row = (
            await conn.execute(
                _SELECT_RESPONSE_FOR_CANDIDATE_CHECK, {"ai_response_id": ai_response_id}
            )
        ).first()
    if response_row is None:
        raise AiResponseNotFoundError(ai_response_id)
    candidate_ids = {
        c.get("master_university_id")
        for c in response_row.response_json.get("ranked_candidates", [])
    }
    if master_university_id not in candidate_ids:
        raise CandidateNotFoundError(ai_response_id, master_university_id)

    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _UPSERT_CANDIDATE_REVIEW,
                {
                    "ai_response_id": ai_response_id,
                    "master_university_id": master_university_id,
                    "review_status": review_status,
                },
            )
        ).one()
    return CandidateReviewResponse(
        ai_response_id=row.ai_response_id,
        master_university_id=row.master_university_id,
        review_status=row.review_status,
        review_status_label=review_status_label(row.review_status),
    )
