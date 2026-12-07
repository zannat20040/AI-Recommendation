import asyncio
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, field_validator

from app.core.admin_auth import AdminUser, require_permission
from app.services import activity as activity_service
from app.services import admin_actions as admin_actions_service
from app.services import excel_removal as excel_removal_service
from app.services import link_discovery as link_discovery_service
from app.services import metadata_delta as metadata_delta_service
from app.services import overview as overview_service
from app.services import retry_sync as retry_sync_service
from app.services import scrape_lock, scrape_progress
from app.services import scraping as scraping_service
from app.services import universities as universities_service
from app.services import university_detail as university_detail_service
from app.services import whitelist as whitelist_service
from app.services.admin_actions import (
    AdminActionNotConfiguredError,
    DeleteEntityReport,
    PineconeDeleteError,
    UniversityHasAlumniError,
)
from app.services.countries import InvalidCountryError
from app.services.excel_removal import RemoveExcelCascadeError, RemoveExcelDataReport
from app.services.link_discovery import (
    DiscoveredLink,
    LinkDiscoveryError,
    LinkDiscoveryNotConfiguredError,
    SiteUnreachableOrEmptyError,
)
from app.services.link_staleness import StaleWhitelistedLink
from app.services.metadata_delta import (
    DeltaNotFoundError,
    DeltaNotReviewableError,
    DeltaReviewValidationError,
    ResolvedField,
)
from app.services.overview import UniversityListPage, UniversitySort, UniversitySummary
from app.services.retry_sync import (
    ChunkNotFoundError,
    ChunkNotRetryableError,
    ChunkRetrySyncReport,
)
from app.services.universities import (
    UniversityAlreadyExistsError,
    UniversityCreate,
    UniversityNotFoundError,
    UniversityRead,
    UniversityRenamePatch,
    UniversityRequirementsPatch,
)
from app.services.university_detail import UniversityDetail
from app.services.whitelist import (
    RemoveCascadeError,
    WhitelistRemovedEntry,
    WhitelistRestoredEntry,
    WhitelistResult,
    WhitelistUrlNotFoundError,
)
from app.worker import (
    cutover_university,
    scrape_university,
    task_is_alive,
)
from app.worker import (
    purge_university as purge_university_task,
)

# Per-route require_permission (universities:read vs universities:write),
# not a blanket router-level dependency -- this router mixes GET (read) and
# POST/PATCH/DELETE (write) endpoints, and a real permission-granular system
# needs to tell them apart even though only one role exists today (see
# admin_auth.py's own docstring).
router = APIRouter(prefix="/universities", tags=["universities"])

_read = Depends(require_permission("universities:read"))
_write = Depends(require_permission("universities:write"))
# Deliberately its own key, not universities:read -- who can see per-run
# stage timing/progress is its own Access Control toggle (2026-10).
_scrape_activity_read = Depends(require_permission("scrape_activity:read"))


class WhitelistRequest(BaseModel):
    urls: list[str] = Field(min_length=1)


class ScrapeRequest(BaseModel):
    """Selective scrape: specific whitelist url ids and/or PDF ids.

    Omit the body entirely for a full scrape of every active source. A body
    with neither field set is rejected — 'scrape nothing' is never intended.
    """

    url_ids: list[int] | None = None
    pdf_ids: list[str] | None = None


class DiscoverLinksRequest(BaseModel):
    url: str = Field(min_length=1, description="Site (or section) URL to map for links")
    limit: int = Field(
        default=100,
        ge=1,
        le=5000,
        description=(
            "Maximum links in the response, applied after merging and deduplicating "
            "all map results (each map request oversamples to compensate for dedup)"
        ),
    )
    search: str | None = Field(
        default=None,
        description=(
            "Comma-separated keywords (max "
            f"{link_discovery_service.MAX_SEARCH_KEYWORDS}); one Firecrawl map search "
            "runs per keyword and the results are merged and deduplicated"
        ),
    )

    @field_validator("search")
    @classmethod
    def _validate_search(cls, value: str | None) -> str | None:
        link_discovery_service.parse_search_keywords(
            value
        )  # raises ValueError with a clear message
        return value


class DiscoverLinksResponse(BaseModel):
    links: list[DiscoveredLink]
    # active whitelisted URLs absent from the fresh scan (unfiltered scans
    # only) — surfaced so the admin can spot and remove dead links
    stale_whitelisted: list[StaleWhitelistedLink] = []


class ScrapeEnqueueResponse(BaseModel):
    task_id: str
    master_university_id: str
    # a stale lock from a provably-dead task was taken over automatically --
    # see enqueue_scrape's own docstring for why this matters
    stale_lock_takeover: bool = False


class CutoverEnqueueResponse(BaseModel):
    task_id: str
    master_university_id: str
    # Real pre-existing bug, found and fixed 2026-10 while adding
    # PurgeEnqueueResponse alongside this class: enqueue_cutover (below)
    # always computed a real stale_takeover value and passed it to this
    # model's constructor, but the field was never declared here -- a plain
    # BaseModel silently drops an unrecognized constructor kwarg rather than
    # erroring, so every real cutover response was missing this key. The
    # frontend's CutoverEnqueueResponseSchema (src/lib/api/universities.ts)
    # has required this field the whole time, so every real "Publish
    # updates" click's response would fail Zod parsing client-side.
    stale_lock_takeover: bool = False


class PurgeEnqueueResponse(BaseModel):
    task_id: str
    master_university_id: str


@router.get("", response_model=list[UniversitySummary], dependencies=[_read])
async def list_universities(request: Request) -> list[UniversitySummary]:
    """Universities with source/chunk/delta status summaries for the admin UI."""
    return await overview_service.list_universities(request.app.state.clients.engine)


@router.get("/page", response_model=UniversityListPage, dependencies=[_read])
async def list_universities_page(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = Query(None, max_length=100),
    country: str | None = Query(None, max_length=100),
    only_needs_sync_retry: bool = False,
    sort: UniversitySort = "name",
) -> UniversityListPage:
    """One server-side page of the universities list: search, country, the
    "needs sync retry" pill and the sort/filter dropdown are applied here, and
    only the requested page's rows are returned. Declared BEFORE
    /{university_id} so "page" is never read as a university id. GET
    /universities (the full list) is unchanged."""
    return await overview_service.list_universities_page(
        request.app.state.clients.engine,
        page=page,
        page_size=page_size,
        search=search,
        country=country,
        only_needs_sync_retry=only_needs_sync_retry,
        sort=sort,
    )


@router.get("/{university_id}", response_model=UniversityDetail, dependencies=[_read])
async def get_university(request: Request, university_id: str) -> UniversityDetail:
    """Full admin view: metadata, whitelist, PDFs, chunk counts, newest delta."""
    try:
        return await university_detail_service.get_university_detail(
            request.app.state.clients.engine, university_id
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


async def _lock_conflict_detail(
    clients: Any, university_id: str, message: str, *, kind: str = "scrape"
) -> dict[str, Any]:
    """Structured 409 body -- real UX fix (2026-08-05): a bare string told
    the user a lock exists and nothing else, indistinguishable from a truly
    stuck run. task_id lets the frontend poll GET /tasks/{task_id} for real
    live status instead of leaving the user at a dead-end error toast;
    elapsed_seconds lets it show "started Xm ago" instead of just "running"."""
    return {
        "message": message,
        "task_id": await scrape_lock.holder(clients.redis, university_id, kind=kind),
        "elapsed_seconds": await scrape_lock.elapsed_seconds(
            clients.redis, university_id, kind=kind
        ),
    }


async def _acquire_both_locks_or_409(
    request: Request, university_id: str, task_id: str, action: str
) -> None:
    """Delete/Purge mutate chunk rows and vectors — a running scrape or cutover
    (or another admin action) must block them, exactly like cutover blocks scrapes."""
    clients = request.app.state.clients
    if not await scrape_lock.acquire(clients.redis, university_id, task_id, kind="cutover"):
        detail = await _lock_conflict_detail(
            clients,
            university_id,
            f"a cutover for {university_id!r} is running — {action} cannot start until it finishes",
            kind="cutover",
        )
        raise HTTPException(status.HTTP_409_CONFLICT, detail)
    if not await scrape_lock.acquire(clients.redis, university_id, task_id, kind="scrape"):
        detail = await _lock_conflict_detail(
            clients,
            university_id,
            f"a scrape for {university_id!r} is running — {action} cannot start until it finishes",
            kind="scrape",
        )
        await scrape_lock.release(clients.redis, university_id, task_id, kind="cutover")
        raise HTTPException(status.HTTP_409_CONFLICT, detail)


async def _release_both_locks(request: Request, university_id: str, task_id: str) -> None:
    clients = request.app.state.clients
    await scrape_lock.release(clients.redis, university_id, task_id, kind="cutover")
    await scrape_lock.release(clients.redis, university_id, task_id, kind="scrape")


@router.delete("/{university_id}", response_model=DeleteEntityReport)
async def delete_university(
    request: Request,
    university_id: str,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> DeleteEntityReport:
    """Delete Entity — Pinecone-first cascade; blocked while alumni still reference it."""
    clients = request.app.state.clients
    if not await universities_service.university_exists(clients.engine, university_id):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"university {university_id!r} does not exist"
        )
    task_id = uuid4().hex
    await _acquire_both_locks_or_409(request, university_id, task_id, "delete")
    try:
        report = await admin_actions_service.delete_university(
            clients.engine, request.app.state.settings, university_id
        )
    except UniversityHasAlumniError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except AdminActionNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except PineconeDeleteError as exc:
        # the fetch-back confirmation failed — nothing was touched in Postgres
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    finally:
        await _release_both_locks(request, university_id, task_id)
    await activity_service.log_action(
        clients.engine,
        user.user_id,
        "university_deleted",
        entity_type="university",
        entity_id=university_id,
    )
    return report


@router.post(
    "/{university_id}/purge",
    response_model=PurgeEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def purge_university(
    request: Request,
    university_id: str,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> PurgeEnqueueResponse:
    """Clean Up / Purge — hard-delete retired content (flagged/superseded chunks,
    removed rows), Pinecone-first, with orphan tracking on partial failure.

    Enqueues the purge_university Celery task; the task id is returned
    immediately (2026-10: previously awaited directly here, the one admin
    action still on the blocking request/response cycle -- a university
    with a large flagged/superseded backlog could make Pinecone's batched
    delete-then-confirm run long enough to look like the whole site had
    hung). Poll GET /tasks/{task_id} for real completion, same pattern as
    Scrape/Cutover."""
    clients = request.app.state.clients
    if not await universities_service.university_exists(clients.engine, university_id):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"university {university_id!r} does not exist"
        )
    task_id = uuid4().hex
    await _acquire_both_locks_or_409(request, university_id, task_id, "purge")
    try:
        purge_university_task.apply_async(args=[university_id], task_id=task_id)
    except Exception:
        await _release_both_locks(request, university_id, task_id)
        raise
    await activity_service.log_action(
        clients.engine,
        user.user_id,
        "purge_started",
        entity_type="university",
        entity_id=university_id,
    )
    return PurgeEnqueueResponse(task_id=task_id, master_university_id=university_id)


@router.post("", response_model=UniversityRead, status_code=status.HTTP_201_CREATED)
async def create_university(
    request: Request,
    payload: UniversityCreate,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> UniversityRead:
    try:
        result = await universities_service.create_university(
            request.app.state.clients.engine, payload
        )
    except UniversityAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except InvalidCountryError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "university_created",
        entity_type="university",
        entity_id=result.master_university_id,
        detail=result.university_name,
    )
    return result


@router.patch("/{university_id}/requirements", response_model=UniversityRead)
async def update_requirements(
    request: Request,
    university_id: str,
    payload: UniversityRequirementsPatch,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> UniversityRead:
    """Manual admin correction of the 12 admission-requirement/cost/array fields
    (2 of the 12 -- available_intakes/available_degrees -- are manual-only, not
    yet confirmable by scrape/delta), distinct from the automatic scrape/delta-
    review path -- see update_requirements in app.services.universities for the
    provenance-audit rationale."""
    clients = request.app.state.clients
    try:
        result = await universities_service.update_requirements(
            clients.engine, clients.redis, university_id, payload
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await activity_service.log_action(
        clients.engine,
        user.user_id,
        "university_requirements_updated",
        entity_type="university",
        entity_id=university_id,
    )
    return result


@router.patch("/{university_id}/name", response_model=UniversityRead)
async def rename_university(
    request: Request,
    university_id: str,
    payload: UniversityRenamePatch,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> UniversityRead:
    """Name-only edit -- explicitly no merge/combine of two university rows
    (out of scope, 2026-09-26 decision). Exists so the data team can rename
    a production university row (e.g. clean up an old CRM-CSV-era
    campus-suffixed name) themselves before mapping a real CRM university
    onto it, rather than needing this done by hand in the database."""
    clients = request.app.state.clients
    try:
        result = await universities_service.rename_university(
            clients.engine, clients.redis, university_id, payload.university_name
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await activity_service.log_action(
        clients.engine,
        user.user_id,
        "university_renamed",
        entity_type="university",
        entity_id=university_id,
        detail=payload.university_name,
    )
    return result


@router.post(
    "/{university_id}/whitelist",
    response_model=WhitelistResult,
    status_code=status.HTTP_201_CREATED,
)
async def add_whitelist_urls(
    request: Request,
    university_id: str,
    payload: WhitelistRequest,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> WhitelistResult:
    try:
        result = await whitelist_service.add_urls(
            request.app.state.clients.engine, university_id, payload.urls
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if result.added:
        await activity_service.log_action(
            request.app.state.clients.engine,
            user.user_id,
            "whitelist_urls_added",
            entity_type="university",
            entity_id=university_id,
            detail=f"{len(result.added)} url(s)",
        )
    return result


@router.post(
    "/{university_id}/whitelist/{url_id}/remove",
    response_model=WhitelistRemovedEntry,
)
async def remove_whitelist_url(
    request: Request,
    university_id: str,
    url_id: int,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> WhitelistRemovedEntry:
    """Flag a whitelist URL as removed (the flag cascade: staging chunks superseded,
    live chunks flagged in PG + Pinecone) — never a hard delete; only Purge hard-deletes."""
    try:
        result = await whitelist_service.flag_url_removed(
            request.app.state.clients.engine,
            request.app.state.settings,
            request.app.state.clients.redis,
            university_id,
            url_id,
        )
    except WhitelistUrlNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except RemoveCascadeError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "whitelist_url_removed",
        entity_type="university",
        entity_id=university_id,
        detail=result.url,
    )
    return result


@router.post(
    "/{university_id}/whitelist/{url_id}/restore",
    response_model=WhitelistRestoredEntry,
)
async def restore_whitelist_url(
    request: Request,
    university_id: str,
    url_id: int,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> WhitelistRestoredEntry:
    """Restore (un-flag) a removed URL; content returns after the next scrape + cutover."""
    try:
        result = await whitelist_service.restore_url(
            request.app.state.clients.engine, university_id, url_id
        )
    except WhitelistUrlNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "whitelist_url_restored",
        entity_type="university",
        entity_id=university_id,
        detail=result.url,
    )
    return result


@router.post(
    "/{university_id}/scrape",
    response_model=ScrapeEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_scrape(
    request: Request,
    university_id: str,
    payload: ScrapeRequest | None = None,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> ScrapeEnqueueResponse:
    """Enqueue the scrape_university Celery task; the task id is returned immediately.

    Without a body, every active source is scraped. With a body, only the
    given whitelist url ids / PDF ids are scraped (per-item re-scrape) —
    unknown or inactive ids are rejected up front.

    At most one scrape per university runs at a time: the Redis lock is taken
    before enqueueing (so there is no race window) and the worker releases it
    when the task finishes or fails.

    A lock held by a provably dead task (a worker killed mid-scrape) is taken
    over automatically -- same mechanism enqueue_cutover already used; before
    2026-08-05 this endpoint took the lock with a plain `acquire`, so a truly
    orphaned scrape lock had no way to clear before its full 30-minute TTL.
    Scrape only ever INSERTs new staging rows (never touches live/scraped
    data), so unlike cutover's stale takeover there is no PG-vs-Pinecone
    consistency to reconcile on takeover here.
    """
    clients = request.app.state.clients
    if not await universities_service.university_exists(clients.engine, university_id):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"university {university_id!r} does not exist"
        )

    url_ids = payload.url_ids if payload else None
    pdf_ids = payload.pdf_ids if payload else None
    if payload is not None and not url_ids and not pdf_ids:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "selective scrape needs at least one url_id or pdf_id "
            "(omit the body to scrape everything)",
        )
    missing_urls, missing_pdfs = await scraping_service.find_missing_source_ids(
        clients.engine, university_id, url_ids, pdf_ids
    )
    if missing_urls or missing_pdfs:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"unknown or inactive sources — url_ids: {missing_urls}, " f"pdf_ids: {missing_pdfs}",
        )

    async def _alive(owner_task_id: str) -> bool:
        return await asyncio.to_thread(task_is_alive, owner_task_id)

    task_id = uuid4().hex
    acquired, stale_takeover = await scrape_lock.acquire_with_stale_takeover(
        clients.redis, university_id, task_id, "scrape", _alive
    )
    if not acquired:
        detail = await _lock_conflict_detail(
            clients, university_id, f"a scrape for {university_id!r} is already running"
        )
        raise HTTPException(status.HTTP_409_CONFLICT, detail)
    try:
        scrape_university.apply_async(
            args=[university_id],
            kwargs={"url_ids": url_ids, "pdf_ids": pdf_ids},
            task_id=task_id,
        )
    except Exception:
        await scrape_lock.release(clients.redis, university_id, task_id)
        raise
    detail = (
        f"selective: {len(url_ids or [])} url(s), {len(pdf_ids or [])} pdf(s)"
        if url_ids or pdf_ids
        else "full scrape"
    )
    await activity_service.log_action(
        clients.engine,
        user.user_id,
        "scrape_started",
        entity_type="university",
        entity_id=university_id,
        detail=detail,
    )
    return ScrapeEnqueueResponse(
        task_id=task_id, master_university_id=university_id, stale_lock_takeover=stale_takeover
    )


@router.get(
    "/{university_id}/scrape-runs",
    response_model=list[scrape_progress.ScrapeRun],
    dependencies=[_scrape_activity_read],
)
async def list_scrape_runs(
    request: Request, university_id: str, limit: int = Query(20, ge=1, le=100)
) -> list[scrape_progress.ScrapeRun]:
    """Recent scrape runs for this university, newest first -- a currently
    running one (if any) is always first, with its live current_stages
    (more than one stage can be in flight at once -- chunk_and_tag and
    delta_check now run concurrently); finished ones carry their full
    stages breakdown so a slow run can still be diagnosed after the fact.
    Backs the admin's scrape-activity tracking page (2026-10, real
    production report: scraping went slow with no way to see where the
    time went short of SSH/container log access)."""
    clients = request.app.state.clients
    if not await universities_service.university_exists(clients.engine, university_id):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"university {university_id!r} does not exist"
        )
    return await scrape_progress.list_runs_for_university(clients.engine, university_id, limit)


@router.post(
    "/{university_id}/cutover",
    response_model=CutoverEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_cutover(
    request: Request,
    university_id: str,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> CutoverEnqueueResponse:
    """Enqueue the cutover_university Celery task; the task id is returned immediately.

    Two locks are taken before enqueueing: the cutover lock blocks concurrent
    cutovers, and the scrape lock keeps a scrape from inserting staging chunks
    mid-flip (a running scrape likewise blocks the cutover). The worker
    releases both when the task finishes or fails.

    A lock held by a provably dead task (a run killed mid-flip) is taken over
    automatically, and the worker is told to reconcile PG-vs-Pinecone
    consistency before flipping — no manual cleanup required.
    """
    clients = request.app.state.clients
    if not await universities_service.university_exists(clients.engine, university_id):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"university {university_id!r} does not exist"
        )

    async def _alive(owner_task_id: str) -> bool:
        return await asyncio.to_thread(task_is_alive, owner_task_id)

    task_id = uuid4().hex
    acquired, cutover_takeover = await scrape_lock.acquire_with_stale_takeover(
        clients.redis, university_id, task_id, "cutover", _alive
    )
    if not acquired:
        detail = await _lock_conflict_detail(
            clients,
            university_id,
            f"a cutover for {university_id!r} is already running",
            kind="cutover",
        )
        raise HTTPException(status.HTTP_409_CONFLICT, detail)
    acquired, scrape_takeover = await scrape_lock.acquire_with_stale_takeover(
        clients.redis, university_id, task_id, "scrape", _alive
    )
    if not acquired:
        detail = await _lock_conflict_detail(
            clients,
            university_id,
            f"a scrape for {university_id!r} is running — cutover cannot start until it finishes",
        )
        await scrape_lock.release(clients.redis, university_id, task_id, kind="cutover")
        raise HTTPException(status.HTTP_409_CONFLICT, detail)
    stale_takeover = cutover_takeover or scrape_takeover
    try:
        cutover_university.apply_async(
            args=[university_id],
            kwargs={"verify_consistency": stale_takeover},
            task_id=task_id,
        )
    except Exception:
        await scrape_lock.release(clients.redis, university_id, task_id, kind="cutover")
        await scrape_lock.release(clients.redis, university_id, task_id, kind="scrape")
        raise
    await activity_service.log_action(
        clients.engine,
        user.user_id,
        "university_published",
        entity_type="university",
        entity_id=university_id,
    )
    return CutoverEnqueueResponse(
        task_id=task_id,
        master_university_id=university_id,
        stale_lock_takeover=stale_takeover,
    )


class ResolveFieldRequest(BaseModel):
    """keep -- leave the live value untouched. accept -- apply the row's own
    proposed value. edit -- apply `value` instead (required for this action
    only)."""

    action: Literal["keep", "accept", "edit"]
    value: Any = None


@router.post(
    "/{university_id}/delta/{field_id}/review",
    response_model=ResolvedField,
    status_code=status.HTTP_201_CREATED,
)
async def review_delta(
    request: Request,
    university_id: str,
    field_id: int,
    payload: ResolveFieldRequest,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> ResolvedField:
    """Resolve one pending metadata field-row -- keep, accept, or edit -- live
    right away, not deferred to a future cutover. See
    metadata_delta.resolve_pending_field for the per-action semantics.
    """
    try:
        result = await metadata_delta_service.resolve_pending_field(
            request.app.state.clients.engine,
            university_id,
            field_id,
            payload.action,
            payload.value,
        )
    except DeltaNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except DeltaNotReviewableError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except DeltaReviewValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "delta_field_reviewed",
        entity_type="university",
        entity_id=university_id,
        detail=f"{payload.action}: {result.field_name}",
    )
    return result


@router.post(
    "/{university_id}/discover-links",
    response_model=DiscoverLinksResponse,
    dependencies=[_write],
)
async def discover_links(
    request: Request, university_id: str, payload: DiscoverLinksRequest
) -> DiscoverLinksResponse:
    try:
        result = await link_discovery_service.discover_links(
            request.app.state.clients.engine,
            request.app.state.settings,
            university_id,
            payload.url,
            payload.limit,
            payload.search,
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except LinkDiscoveryNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except SiteUnreachableOrEmptyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except LinkDiscoveryError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return DiscoverLinksResponse(links=result.links, stale_whitelisted=result.stale_whitelisted)


@router.post(
    "/{university_id}/remove-excel-data",
    response_model=RemoveExcelDataReport,
)
async def remove_excel_data(
    request: Request,
    university_id: str,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> RemoveExcelDataReport:
    """Manually flag every live source_type='excel' chunk for this university
    (PG + Pinecone, confirmed) and flip data_source back to 'scraped' -- a
    completely separate, manually-triggered action, not wired into cutover.
    Never a hard delete; the existing Purge action hard-deletes the
    now-flagged chunks like any other retired content."""
    try:
        result = await excel_removal_service.remove_excel_data(
            request.app.state.clients.engine,
            request.app.state.settings,
            request.app.state.clients.redis,
            university_id,
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except RemoveExcelCascadeError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "excel_data_removed",
        entity_type="university",
        entity_id=university_id,
    )
    return result


@router.post(
    "/{university_id}/chunks/{chunk_id}/retry-sync",
    response_model=ChunkRetrySyncReport,
)
async def retry_chunk_sync(
    request: Request,
    university_id: str,
    chunk_id: int,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> ChunkRetrySyncReport:
    """Retry Pinecone Sync for one orphaned chunk -- re-embeds and
    re-upserts its already-stored raw_chunked_data, no re-scrape. Eligible:
    a live chunk (status='scraped'), or a staging chunk not yet superseded
    by a later scrape -- the exact condition that otherwise blocks
    cutover's completeness check for the WHOLE batch over just one or two
    bad embeds (2026-10). Rejects flagged rows and already-superseded
    staging rows -- those have a working remedy already (Purge).
    university_id is part of the URL for a predictable admin-panel route
    shape; the row lookup itself is scoped by chunk_id alone, same as every
    other chunk_id = ANY(...)-style query elsewhere in this codebase."""
    try:
        result = await retry_sync_service.retry_chunk_sync(
            request.app.state.clients.engine, request.app.state.settings, chunk_id
        )
    except ChunkNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ChunkNotRetryableError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "chunk_retry_synced",
        entity_type="university",
        entity_id=university_id,
        detail=f"chunk {chunk_id}",
    )
    return result
