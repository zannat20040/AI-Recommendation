"""CRM-facing, shared-verification, and admin read routes for the student
document-upload pipeline (Phase 1).

2026-08-03 admin-RBAC migration: crm_router and submissions_router are
UNCHANGED -- genuinely CRM-facing (crm_router, external CRM developers) or
explicitly shared between CRM and the admin panel by design
(submissions_router's /verify) -- both stay on the static secret gate
(app.core.auth.require_shared_secret) exclusively, deliberately NOT a real
multi-tenant auth system, see that module's docstring. admin_submissions_router
is DIFFERENT: real-confirmed to be the admin panel's own internal routes only
(no CRM caller), so it now uses the real per-user RBAC system instead
(app.core.admin_auth.require_permission) -- records:read/leads:read/
leads:review, per-route.

POST /widget/submit-documents (the public upload endpoint) lives in
widget.py instead, since it must NOT be behind either gate.

2026-08-06: real documents now go to Cloudflare R2
(app.services.file_storage) instead of local disk -- crm_get_document/
admin_get_document below redirect to the real R2 URL for those rows
rather than proxying bytes, see student_submissions.py's own
get_submission_document_location docstring.

CRITICAL: the shared secret crm_router/submissions_router require must only
ever be sent server-to-server. Any future embedding widget that wants to
call these routes MUST proxy the request through its own backend -- never
call them directly from browser-side JS.
"""

from datetime import UTC, datetime
from typing import Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.core.admin_auth import require_permission
from app.core.auth import require_shared_secret
from app.services import admin_actions as admin_actions_service
from app.services import search_cache
from app.services import student_submission_admin as service
from app.services.admin_actions import (
    AdminActionNotConfiguredError,
    DeleteStudentSubmissionReport,
    PineconeDeleteError,
)
from app.services.approved_corpus import (
    orphan_approved_recommendations_for_ai_response,
    sync_approved_recommendation,
)
from app.services.matching import MatchResult, search, select_depth
from app.services.student_submission_admin import (
    AiResponseNotFoundError,
    CandidateNotFoundError,
    CandidateReviewResponse,
    DocumentNotFoundError,
    LeadListItem,
    LeadListPage,
    RecordListItem,
    RecordListPage,
    ReviewCandidateRequest,
    SubmissionDetail,
    SubmissionSummary,
    persist_ai_response,
)
from app.services.student_submissions import SubmissionNotFoundError
from app.services.widget import StudentProfilePayload

crm_router = APIRouter(prefix="/crm", tags=["crm"], dependencies=[Depends(require_shared_secret)])
submissions_router = APIRouter(
    prefix="/submissions", tags=["submissions"], dependencies=[Depends(require_shared_secret)]
)
# Real admin-panel-only routes (confirmed: no CRM caller) -- per-route
# require_permission, not router-level, since this mixes records:read/
# leads:read/leads:review.
admin_submissions_router = APIRouter(prefix="/admin", tags=["admin-submissions"])

_records_read = Depends(require_permission("records:read"))
_leads_read = Depends(require_permission("leads:read"))
_leads_review = Depends(require_permission("leads:review"))
_leads_delete = Depends(require_permission("leads:delete"))


@crm_router.get("/submissions/{submission_id}", response_model=SubmissionDetail)
async def crm_get_submission(request: Request, submission_id: str) -> SubmissionDetail:
    """Personal info + raw document metadata + AI response + extracted
    info, joined in one call, for external CRM developers to build their
    own UI against."""
    try:
        return await service.get_submission(request.app.state.clients.engine, submission_id)
    except SubmissionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@crm_router.post("/matches", response_model=MatchResult)
async def crm_search_matches(
    request: Request, payload: StudentProfilePayload, background_tasks: BackgroundTasks
) -> MatchResult:
    """Live-invoke the matching engine for a CRM-supplied profile and
    return the FULL-depth result immediately -- no lock, no email gate, no
    PDF report, no Celery enqueue (see app/api/routes/matching.py's own
    POST /matching/search for the public, shallow-depth counterpart this
    mirrors). Not separately rate-limited the way /matching/search is --
    this route is already behind the shared-secret server-to-server gate,
    same trust tier as every other /crm/* route.

    Mirrors /matching/search's own conditional persistence exactly: if the
    CRM supplies a real payload.submission_id, the full result is still
    persisted to student_submission_ai_responses (so a CRM-originated
    search shows up in /admin/records and /admin/leads the same way a
    widget search does) -- optional/ignored otherwise."""
    clients = request.app.state.clients
    result = await search(clients.engine, request.app.state.settings, clients.redis, payload)
    if payload.submission_id is not None:
        background_tasks.add_task(
            persist_ai_response, clients.engine, payload.submission_id, result.model_dump_json()
        )
    return select_depth(result, "deep")


@crm_router.get("/submissions/{submission_id}/documents/{document_id}")
async def crm_get_document(request: Request, submission_id: str, document_id: str) -> Response:
    """Real documents live in the CRM's own upload storage (2026-10-01 on,
    file_storage_provider="crm") or R2 (file_storage_provider="r2") --
    r2:// rows redirect to the object's own URL rather than proxying bytes
    through this backend; crm:// rows proxy (the CRM gives no per-object
    Content-Disposition control, so this backend fetches the bytes itself
    to still serve the original filename). Legacy local://-stored rows
    (uploaded before the original R2 switch) still stream bytes directly,
    same as always. Kept as a separate route from the metadata call above
    so a submission listing never has to inline binary data."""
    try:
        location = await service.get_submission_document_location(
            request.app.state.clients.engine,
            request.app.state.settings,
            submission_id,
            document_id,
        )
    except DocumentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if location.redirect_url is not None:
        return RedirectResponse(
            location.redirect_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT
        )
    return Response(
        content=location.data,
        media_type=location.media_type,
        headers={"Content-Disposition": f'attachment; filename="{location.filename}"'},
    )


class VerifyRequest(BaseModel):
    counsellor_verified: bool


class VerifyResponse(BaseModel):
    submission_id: str
    counsellor_verified: bool


@submissions_router.patch("/{submission_id}/verify", response_model=VerifyResponse)
async def verify_submission(
    request: Request, submission_id: str, payload: VerifyRequest
) -> VerifyResponse:
    """Shared between the CRM and the admin panel -- same route, same
    gate, so neither has to duplicate this logic."""
    try:
        await service.set_counsellor_verified(
            request.app.state.clients.engine, submission_id, payload.counsellor_verified
        )
    except SubmissionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return VerifyResponse(
        submission_id=submission_id, counsellor_verified=payload.counsellor_verified
    )


@admin_submissions_router.get(
    "/submissions", response_model=list[SubmissionSummary], dependencies=[_records_read]
)
async def admin_list_submissions(request: Request) -> list[SubmissionSummary]:
    """Includes a query-time `stale` flag (unverified AND older than 60
    days) -- no auto-delete, this just surfaces it for review."""
    return await service.list_submissions(request.app.state.clients.engine)


@admin_submissions_router.get(
    "/submissions/{submission_id}",
    response_model=SubmissionDetail,
    dependencies=[_records_read],
)
async def admin_get_submission(request: Request, submission_id: str) -> SubmissionDetail:
    try:
        return await service.get_submission(request.app.state.clients.engine, submission_id)
    except SubmissionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@admin_submissions_router.get(
    "/submissions/{submission_id}/documents/{document_id}", dependencies=[_records_read]
)
async def admin_get_document(request: Request, submission_id: str, document_id: str) -> Response:
    """Same service call and same shape as crm_get_document above
    (separate route, same underlying data, mirroring the existing
    admin_get_submission/crm_get_submission split elsewhere in this file:
    one namespace per consumer, same shared secret, no duplicated logic
    below the route)."""
    try:
        location = await service.get_submission_document_location(
            request.app.state.clients.engine,
            request.app.state.settings,
            submission_id,
            document_id,
        )
    except DocumentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if location.redirect_url is not None:
        return RedirectResponse(
            location.redirect_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT
        )
    return Response(
        content=location.data,
        media_type=location.media_type,
        headers={"Content-Disposition": f'attachment; filename="{location.filename}"'},
    )


@admin_submissions_router.get(
    "/records", response_model=list[RecordListItem], dependencies=[_records_read]
)
async def admin_list_records(request: Request) -> list[RecordListItem]:
    """Admin record-visibility Phase 2 (renamed from /leads, 2026-08-01):
    one row per stored AI recommendation (not per record) -- see
    RecordListItem's own docstring for why."""
    return await service.list_records(request.app.state.clients.engine)


@admin_submissions_router.get(
    "/records/page", response_model=RecordListPage, dependencies=[_records_read]
)
async def admin_list_records_page(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    tab: Literal["all", "unreviewed", "approved", "flagged"] = "all",
    search: str | None = Query(None, max_length=100),
) -> RecordListPage:
    """One server-side page of the Records list (newest first): the tab filter,
    name/status search and the per-tab counts are computed in SQL, so the
    browser never holds every record. GET /admin/records (the full unpaged
    list) is unchanged."""
    return await service.list_records_page(
        request.app.state.clients.engine,
        page=page,
        page_size=page_size,
        tab=tab,
        search=search.strip() if search and search.strip() else None,
    )


@admin_submissions_router.get(
    "/leads", response_model=list[LeadListItem], dependencies=[_leads_read]
)
async def admin_list_leads(request: Request) -> list[LeadListItem]:
    """Feature 2 (2026-08-01) lead-management list -- one row per student,
    distinct from /records's one-row-per-AI-response shape. See
    LeadListItem's own docstring."""
    return await service.list_leads(request.app.state.clients.engine)


@admin_submissions_router.get(
    "/leads/page", response_model=LeadListPage, dependencies=[_leads_read]
)
async def admin_list_leads_page(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    tab: Literal["all", "unreviewed", "approved", "flagged"] = "all",
    priority: Literal["all", "high", "low"] = "all",
    sort: Literal["created_at", "priority"] = "created_at",
    date_from: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    search: str | None = Query(None, max_length=100),
) -> LeadListPage:
    """One server-side page of the Leads list (newest first unless sort says
    otherwise): filtering, search, the per-tab counts and the headline stats
    are all computed in SQL, so the browser never holds the whole table.
    GET /admin/leads (the full unpaged list) is unchanged."""
    return await service.list_leads_page(
        request.app.state.clients.engine,
        page=page,
        page_size=page_size,
        tab=tab,
        priority=priority,
        sort=sort,
        date_from=date_from,
        date_to=date_to,
        search=search.strip() if search and search.strip() else None,
    )


@admin_submissions_router.get("/leads/export", dependencies=[_leads_read, _records_read])
async def admin_export_leads_csv(
    request: Request,
    tab: Literal["all", "unreviewed", "approved", "flagged"] = "all",
    priority: Literal["all", "high", "low"] = "all",
    date_from: str | None = None,
    date_to: str | None = None,
    search: str | None = None,
) -> Response:
    """Full per-lead detail, server-generated -- mirrors the Leads page's
    own matchesTab()/matchesNonTabFilters() filter semantics exactly, so
    "what you see is what you export" holds with the filtering computed
    here instead of client-side. tab/priority are FastAPI-validated
    Literal types (422 on anything else), so no raw, unvalidated string
    ever reaches the SQL predicate builder.

    Gated by BOTH leads:read (the page this lives on) and records:read
    (the underlying data -- cgpa/test scores/nationality/etc. -- is
    already only ever shown one-record-at-a-time behind records:read via
    StudentProfileModal; requiring both here keeps that same real
    sensitivity boundary for the bulk export, rather than letting
    leads:read alone unlock data leads:read has never granted access to
    anywhere else)."""
    clients = request.app.state.clients
    csv_text = await service.export_leads_csv(
        clients.engine,
        request.app.state.settings,
        tab=tab,
        priority=priority,
        date_from=date_from,
        date_to=date_to,
        search=search,
    )
    date_part = (
        f"{date_from or 'start'}_to_{date_to or 'today'}"
        if date_from or date_to
        else datetime.now(UTC).date().isoformat()
    )
    filename = f"leads_export_{date_part}.csv"
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@admin_submissions_router.patch(
    "/ai-responses/{ai_response_id}/candidates/{master_university_id}/review",
    response_model=CandidateReviewResponse,
    dependencies=[_leads_review],
)
async def admin_review_candidate(
    request: Request,
    ai_response_id: int,
    master_university_id: str,
    payload: ReviewCandidateRequest,
    background_tasks: BackgroundTasks,
) -> CandidateReviewResponse:
    """Approve/flag ONE candidate university within one stored recommendation
    (2026-08-16, replacing the old whole-response review_status -- see
    migration fb55dee2bac5) -- distinct from verify_submission above, which
    sets counsellor_verified on the whole lead.

    3rd matching tier (docs/roadmap.md §9.15): an Approve fires a real
    fire-and-forget corpus-sync background task, scoped to just this one
    candidate (same BackgroundTasks pattern as /matching/search's own
    persist_ai_response call) -- runs AFTER this response is already built,
    never slows or blocks the counsellor's own action. A Flag orphans any
    corpus row a PRIOR approval of this same candidate already synced, so a
    now-disavowed recommendation stops influencing future matches, without
    touching this response's OTHER, still-approved candidates (see
    orphan_approved_recommendations_for_ai_response's own docstring)."""
    try:
        result = await service.set_candidate_review_status(
            request.app.state.clients.engine,
            ai_response_id,
            master_university_id,
            payload.review_status,
        )
    except AiResponseNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except CandidateNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    engine = request.app.state.clients.engine
    redis = request.app.state.clients.redis
    settings = request.app.state.settings

    # The corpus change only takes effect once the background write finishes,
    # so the search cache is flushed AFTER it (flushing first would let a
    # search re-cache the old answer in between).
    async def _sync_then_flush() -> None:
        await sync_approved_recommendation(engine, settings, ai_response_id, master_university_id)
        await search_cache.invalidate_all(redis)

    async def _orphan_then_flush() -> None:
        await orphan_approved_recommendations_for_ai_response(
            engine, ai_response_id, master_university_id
        )
        await search_cache.invalidate_all(redis)

    background_tasks.add_task(
        _sync_then_flush if payload.review_status == "approved" else _orphan_then_flush
    )
    return result


@admin_submissions_router.delete(
    "/leads/{submission_id}",
    response_model=DeleteStudentSubmissionReport,
    dependencies=[_leads_delete],
)
async def admin_delete_lead(request: Request, submission_id: str) -> DeleteStudentSubmissionReport:
    """Hard-delete a lead (student_submissions row) and everything that
    depends on it -- recommendations, AI responses, candidate reviews,
    contact info, uploaded documents, and any approved-recommendation corpus
    rows (Pinecone vector deleted and confirmed first; see
    admin_actions.delete_student_submission's own docstring). Deliberately a
    separate, narrower permission (leads:delete) from leads:review -- same
    reasoning as course_entries:delete vs course_entries:write."""
    try:
        return await admin_actions_service.delete_student_submission(
            request.app.state.clients.engine, request.app.state.settings, submission_id
        )
    except SubmissionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except AdminActionNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except PineconeDeleteError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
