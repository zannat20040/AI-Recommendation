from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator

from app.services import link_discovery as link_discovery_service
from app.services import scrape_lock
from app.services import universities as universities_service
from app.services import whitelist as whitelist_service
from app.services.link_discovery import (
    DiscoveredLink,
    LinkDiscoveryError,
    LinkDiscoveryNotConfiguredError,
    SiteUnreachableOrEmptyError,
)
from app.services.universities import (
    UniversityAlreadyExistsError,
    UniversityCreate,
    UniversityNotFoundError,
    UniversityRead,
)
from app.services.whitelist import (
    WhitelistRemovedEntry,
    WhitelistResult,
    WhitelistUrlNotFoundError,
)
from app.worker import cutover_university, scrape_university

router = APIRouter(prefix="/universities", tags=["universities"])


class WhitelistRequest(BaseModel):
    urls: list[str] = Field(min_length=1)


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


class ScrapeEnqueueResponse(BaseModel):
    task_id: str
    master_university_id: str


class CutoverEnqueueResponse(BaseModel):
    task_id: str
    master_university_id: str


@router.post("", response_model=UniversityRead, status_code=status.HTTP_201_CREATED)
async def create_university(request: Request, payload: UniversityCreate) -> UniversityRead:
    try:
        return await universities_service.create_university(
            request.app.state.clients.engine, payload
        )
    except UniversityAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post(
    "/{university_id}/whitelist",
    response_model=WhitelistResult,
    status_code=status.HTTP_201_CREATED,
)
async def add_whitelist_urls(
    request: Request, university_id: str, payload: WhitelistRequest
) -> WhitelistResult:
    try:
        return await whitelist_service.add_urls(
            request.app.state.clients.engine, university_id, payload.urls
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post(
    "/{university_id}/whitelist/{url_id}/remove",
    response_model=WhitelistRemovedEntry,
)
async def remove_whitelist_url(
    request: Request, university_id: str, url_id: int
) -> WhitelistRemovedEntry:
    """Flag a whitelist URL as removed — never a hard delete; only Purge hard-deletes."""
    try:
        return await whitelist_service.flag_url_removed(
            request.app.state.clients.engine, university_id, url_id
        )
    except WhitelistUrlNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post(
    "/{university_id}/scrape",
    response_model=ScrapeEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_scrape(request: Request, university_id: str) -> ScrapeEnqueueResponse:
    """Enqueue the scrape_university Celery task; the task id is returned immediately.

    At most one scrape per university runs at a time: the Redis lock is taken
    before enqueueing (so there is no race window) and the worker releases it
    when the task finishes or fails.
    """
    clients = request.app.state.clients
    if not await universities_service.university_exists(clients.engine, university_id):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"university {university_id!r} does not exist"
        )

    task_id = uuid4().hex
    if not await scrape_lock.acquire(clients.redis, university_id, task_id):
        in_flight = await scrape_lock.holder(clients.redis, university_id)
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"a scrape for {university_id!r} is already running (task {in_flight})",
        )
    try:
        scrape_university.apply_async(args=[university_id], task_id=task_id)
    except Exception:
        await scrape_lock.release(clients.redis, university_id, task_id)
        raise
    return ScrapeEnqueueResponse(task_id=task_id, master_university_id=university_id)


@router.post(
    "/{university_id}/cutover",
    response_model=CutoverEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_cutover(request: Request, university_id: str) -> CutoverEnqueueResponse:
    """Enqueue the cutover_university Celery task; the task id is returned immediately.

    Two locks are taken before enqueueing: the cutover lock blocks concurrent
    cutovers, and the scrape lock keeps a scrape from inserting staging chunks
    mid-flip (a running scrape likewise blocks the cutover). The worker
    releases both when the task finishes or fails.
    """
    clients = request.app.state.clients
    if not await universities_service.university_exists(clients.engine, university_id):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"university {university_id!r} does not exist"
        )

    task_id = uuid4().hex
    if not await scrape_lock.acquire(clients.redis, university_id, task_id, kind="cutover"):
        in_flight = await scrape_lock.holder(clients.redis, university_id, kind="cutover")
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"a cutover for {university_id!r} is already running (task {in_flight})",
        )
    if not await scrape_lock.acquire(clients.redis, university_id, task_id, kind="scrape"):
        in_flight = await scrape_lock.holder(clients.redis, university_id)
        await scrape_lock.release(clients.redis, university_id, task_id, kind="cutover")
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"a scrape for {university_id!r} is running (task {in_flight}) — "
            "cutover cannot start until it finishes",
        )
    try:
        cutover_university.apply_async(args=[university_id], task_id=task_id)
    except Exception:
        await scrape_lock.release(clients.redis, university_id, task_id, kind="cutover")
        await scrape_lock.release(clients.redis, university_id, task_id, kind="scrape")
        raise
    return CutoverEnqueueResponse(task_id=task_id, master_university_id=university_id)


@router.post("/{university_id}/discover-links", response_model=DiscoverLinksResponse)
async def discover_links(
    request: Request, university_id: str, payload: DiscoverLinksRequest
) -> DiscoverLinksResponse:
    try:
        links = await link_discovery_service.discover_links(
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
    return DiscoverLinksResponse(links=links)
