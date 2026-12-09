"""Admin API for course discovery and refresh/ingest runs
(docs/adr-intake-based-courses.md). Same permission keys as the course catalog.

Discovery and runs are long: they are Celery tasks, the request only enqueues
and the page polls the small status endpoints.
"""

import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.core.admin_auth import AdminUser, require_permission
from app.services import course_discovery, refresh_engine
from app.services.llm import LLMRateLimitError, get_structured_llm
from app.services.refresh_engine import (
    NothingToRefreshError,
    RunAlreadyActiveError,
    RunItem,
    RunNotFoundError,
    RunStateError,
)
from app.services.universities import UniversityNotFoundError

router = APIRouter(prefix="/universities/{university_id}/course-sources", tags=["course-refresh"])

_read = Depends(require_permission("course_entries:read"))
_write_user = Depends(require_permission("course_entries:write"))


async def _require_university(request: Request, university_id: str) -> None:
    from app.services import universities

    if not await universities.university_exists(request.app.state.clients.engine, university_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"university {university_id!r} not found")


# ── discovery ─────────────────────────────────────────────────────────


class DiscoveryRequest(BaseModel):
    base_url: str | None = Field(default=None, max_length=500)


class DiscoveryStarted(BaseModel):
    task_id: str


class OfficialWebsite(BaseModel):
    url: str | None = Field(default=None, max_length=500)


@router.get("/website", response_model=OfficialWebsite, dependencies=[_read])
async def get_website(request: Request, university_id: str) -> OfficialWebsite:
    await _require_university(request, university_id)
    url = await course_discovery.get_official_website(
        request.app.state.clients.engine, university_id
    )
    return OfficialWebsite(url=url)


@router.put("/website", response_model=OfficialWebsite)
async def set_website(
    request: Request, university_id: str, payload: OfficialWebsite, user: AdminUser = _write_user
) -> OfficialWebsite:
    """The root website is stored apart from the whitelist on purpose: whitelist
    links get scraped, a root domain must never be."""
    await _require_university(request, university_id)
    url = (payload.url or "").strip() or None
    if url is not None and not url.lower().startswith(("http://", "https://")):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "address must start with http:// or https://"
        )
    await course_discovery.set_official_website(
        request.app.state.clients.engine, university_id, url
    )
    return OfficialWebsite(url=url)


@router.post("/discovery", response_model=DiscoveryStarted, status_code=status.HTTP_202_ACCEPTED)
async def start_discovery(
    request: Request,
    university_id: str,
    payload: DiscoveryRequest,
    user: AdminUser = _write_user,
) -> DiscoveryStarted:
    from app.worker import (
        discover_university_courses,
        discovery_run_is_stale,
        discovery_status_key,
    )

    await _require_university(request, university_id)
    try:
        await course_discovery.resolve_base_url(
            request.app.state.clients.engine, university_id, payload.base_url
        )
    except course_discovery.NoBaseUrlError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    redis = request.app.state.clients.redis
    key = discovery_status_key(university_id)
    existing = await redis.get(key)
    if (
        existing
        and json.loads(existing).get("status") in ("queued", "running")
        and not await discovery_run_is_stale(redis, key)
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "discovery already running")
    # "queued" until the worker really starts (the worker does one job at a time)
    await redis.set(key, json.dumps({"status": "queued"}), ex=3600)
    task = discover_university_courses.delay(university_id, payload.base_url)
    return DiscoveryStarted(task_id=task.id)


@router.get("/discovery", dependencies=[_read])
async def discovery_status(request: Request, university_id: str) -> dict[str, Any]:
    from app.worker import discovery_run_is_stale, discovery_status_key

    redis = request.app.state.clients.redis
    key = discovery_status_key(university_id)
    raw = await redis.get(key)
    if not raw:
        return {"status": "idle"}
    state: dict[str, Any] = json.loads(raw)
    if state.get("status") in ("queued", "running") and await discovery_run_is_stale(redis, key):
        return {
            "status": "failed",
            "error_class": "stalled",
            "error": "The search stopped before it finished. Press the button again.",
        }
    return state


@router.get("/discovered", response_model=course_discovery.DiscoveredUrlPage, dependencies=[_read])
async def list_discovered(
    request: Request,
    university_id: str,
    state: Literal["new", "accepted", "ignored", "gone"] | None = None,
    category: str | None = Query(default=None, max_length=30),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> course_discovery.DiscoveredUrlPage:
    return await course_discovery.list_discovered(
        request.app.state.clients.engine,
        university_id,
        state=state,
        category=category,
        limit=limit,
        offset=offset,
    )


class StateChange(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    state: Literal["accepted", "ignored", "new"]


@router.post("/discovered/state", dependencies=[_write_user])
async def change_discovered_state(
    request: Request, university_id: str, payload: StateChange
) -> dict[str, int]:
    changed = await course_discovery.set_state(
        request.app.state.clients.engine, university_id, payload.ids, payload.state
    )
    return {"changed": changed}


# ── runs ──────────────────────────────────────────────────────────────


class RunCreate(BaseModel):
    mode: Literal["refresh", "ingest"] = "refresh"
    intake_ids: list[int] | None = Field(default=None, max_length=2000)
    month: int | None = Field(default=None, ge=1, le=12)
    term: Literal["fall", "winter", "spring", "summer"] | None = None
    year: int | None = Field(default=None, ge=2000, le=2100)
    page_url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://\S+$")
    auto: bool = False  # the one-click update: finds its own pages, general pages included


def _enqueue(run_id: int) -> None:
    from app.worker import run_course_refresh

    run_course_refresh.delay(run_id)


@router.post("/runs", response_model=refresh_engine.Run, status_code=status.HTTP_202_ACCEPTED)
async def create_run(
    request: Request,
    university_id: str,
    payload: RunCreate,
    user: AdminUser = _write_user,
) -> refresh_engine.Run:
    await _require_university(request, university_id)
    if payload.month is not None and payload.term is not None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "give a month or a term, not both"
        )
    if (payload.month is None and payload.term is None) != (payload.year is None):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "give the month (or term) and the year together"
        )
    try:
        run = await refresh_engine.create_run(
            request.app.state.clients.engine,
            university_id,
            mode=payload.mode,
            intake_ids=payload.intake_ids,
            month=payload.month,
            term=payload.term,
            year=payload.year,
            page_url=payload.page_url,
            auto=payload.auto,
            created_by=user.user_id,
        )
    except RunAlreadyActiveError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except NothingToRefreshError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    _enqueue(run.id)
    return run


@router.get("/runs/latest", response_model=refresh_engine.Run | None, dependencies=[_read])
async def latest_run(request: Request, university_id: str) -> refresh_engine.Run | None:
    return await refresh_engine.latest_run(request.app.state.clients.engine, university_id)


@router.get("/runs/{run_id}", response_model=refresh_engine.Run, dependencies=[_read])
async def get_run(request: Request, university_id: str, run_id: int) -> refresh_engine.Run:
    try:
        return await refresh_engine.get_university_run(
            request.app.state.clients.engine, university_id, run_id
        )
    except RunNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.get("/runs/{run_id}/items", response_model=list[RunItem], dependencies=[_read])
async def list_run_items(
    request: Request,
    university_id: str,
    run_id: int,
    state: Literal["pending", "running", "done", "skipped", "needs_paste"] | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[RunItem]:
    try:
        await refresh_engine.get_university_run(
            request.app.state.clients.engine, university_id, run_id
        )
    except RunNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return await refresh_engine.list_items(
        request.app.state.clients.engine, run_id, state=state, limit=limit, offset=offset
    )


class ResumeRequest(BaseModel):
    retry_skipped: bool = False


@router.post("/runs/{run_id}/resume", response_model=refresh_engine.Run)
async def resume_run(
    request: Request,
    university_id: str,
    run_id: int,
    payload: ResumeRequest,
    user: AdminUser = _write_user,
) -> refresh_engine.Run:
    try:
        run = await refresh_engine.prepare_resume(
            request.app.state.clients.engine,
            university_id,
            run_id,
            retry_skipped=payload.retry_skipped,
        )
    except RunNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except RunStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    _enqueue(run.id)
    return run


@router.post("/runs/{run_id}/cancel", response_model=refresh_engine.Run)
async def cancel_run(
    request: Request, university_id: str, run_id: int, user: AdminUser = _write_user
) -> refresh_engine.Run:
    try:
        return await refresh_engine.cancel_run(
            request.app.state.clients.engine, university_id, run_id
        )
    except RunNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except RunStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


class PasteRequest(BaseModel):
    text: str = Field(min_length=200, max_length=200_000)


@router.post("/runs/{run_id}/items/{item_id}/paste", response_model=RunItem)
async def paste_item(
    request: Request,
    university_id: str,
    run_id: int,
    item_id: int,
    payload: PasteRequest,
    user: AdminUser = _write_user,
) -> RunItem:
    try:
        return await refresh_engine.paste_item(
            request.app.state.clients.engine,
            request.app.state.settings,
            request.app.state.clients.redis,
            get_structured_llm(request.app.state.settings),
            university_id,
            run_id,
            item_id,
            payload.text,
            actor=user.user_id,
        )
    except RunNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except RunStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except LLMRateLimitError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "AI quota exhausted; try again later"
        ) from exc
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
