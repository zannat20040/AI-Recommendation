"""Admin-UI bulk course-entry import, sourced from the real, live CRM
course-detail API (app.shabujglobal.com -- app/services/crm_client.py,
strictly read-only). See app/services/course_entry_import.py for the full
multi-step design (sync -> map universities -> validate -> commit) and why
commit runs as a background task instead of inline in the request.

Same course_entries:read/write permission keys as the rest of the
course-entries feature (course_entries.py) -- this is squarely part of that
feature, just the bulk-import path instead of the one-at-a-time form.
"""

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel

from app.core.admin_auth import require_permission
from app.services import course_entry_import as import_service
from app.services import course_import_lock

router = APIRouter(prefix="/course-entries/import", tags=["course-entries-import"])

_read = Depends(require_permission("course_entries:read"))
_write = Depends(require_permission("course_entries:write"))


class SyncRequest(BaseModel):
    # None/omitted body = pull everything, the original behavior. A real
    # list scopes the pull to just those real CRM intake ids -- see
    # GET /intakes below for how an admin picks them, and
    # crm_client.fetch_crm_courses' own docstring for why this is a real
    # server-side CRM filter, not a client-side discard-after-fetch.
    intake_ids: list[int] | None = None


@router.post(
    "/sync",
    response_model=import_service.SyncStatus,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[_write],
)
async def start_sync(
    request: Request, background_tasks: BackgroundTasks, payload: SyncRequest | None = None
) -> import_service.SyncStatus:
    """Kicks off a real CRM pull as a background task and returns
    immediately -- a real ~44.5k-row pull is dozens of paginated HTTP
    calls to the CRM, too slow to hold the request (and the admin's
    browser tab) open for. Progress is polled via GET
    /sync/{sync_id}/status (same shape as commit-status below); the pull
    itself keeps running server-side even if the tab closes."""
    redis = request.app.state.clients.redis
    sync_id = f"sync-{uuid.uuid4().hex[:12]}"
    initial_status = await import_service.start_sync_from_crm(redis, sync_id)
    intake_ids = payload.intake_ids if payload is not None else None
    background_tasks.add_task(
        import_service.run_sync_from_crm,
        redis,
        request.app.state.settings,
        sync_id,
        intake_ids,
    )
    return initial_status


@router.get(
    "/sync/{sync_id}/status",
    response_model=import_service.SyncStatus,
    dependencies=[_read],
)
async def get_sync_status(request: Request, sync_id: str) -> import_service.SyncStatus:
    return await import_service.get_sync_status(request.app.state.clients.redis, sync_id)


@router.get(
    "/intakes",
    response_model=list[import_service.IntakeOption],
    dependencies=[_read],
)
async def list_intakes(request: Request) -> list[import_service.IntakeOption]:
    """Real CRM intakes (id/name/is_open) for the sync step's intake
    picker -- see import_service.list_crm_intakes."""
    clients = request.app.state.clients
    return await import_service.list_crm_intakes(clients.redis, request.app.state.settings)


@router.get(
    "/sessions/{session_id}", response_model=import_service.ImportSession, dependencies=[_read]
)
async def get_import_session(request: Request, session_id: str) -> import_service.ImportSession:
    try:
        return await import_service.get_session(request.app.state.clients.redis, session_id)
    except import_service.SessionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.get(
    "/mapping",
    response_model=dict[str, import_service.MappingEntry],
    dependencies=[_read],
)
async def get_mapping(request: Request) -> dict[str, import_service.MappingEntry]:
    """Global, not session-scoped -- every mapping decision ever made,
    across every CSV/CRM import session, since a manual mapping decision
    must survive forever (see course_entry_import.py's module docstring)."""
    return await import_service.get_mapping(request.app.state.clients.engine)


@router.put(
    "/mapping",
    response_model=dict[str, import_service.MappingEntry],
    dependencies=[_write],
)
async def update_mapping(
    request: Request, updates: dict[str, import_service.MappingEntry]
) -> dict[str, import_service.MappingEntry]:
    clients = request.app.state.clients
    return await import_service.update_mapping(
        clients.engine, updates, request.app.state.settings, clients.redis
    )


@router.post(
    "/sessions/{session_id}/validate",
    response_model=import_service.ValidationReport,
    dependencies=[_read],
)
async def validate_session(request: Request, session_id: str) -> import_service.ValidationReport:
    try:
        return await import_service.validate_session(
            request.app.state.clients.engine, request.app.state.clients.redis, session_id
        )
    except import_service.SessionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.get("/sessions/{session_id}/validate/export", dependencies=[_read])
async def export_validation_csv(request: Request, session_id: str) -> Response:
    """Every row's outcome, uncapped -- the on-screen review only samples
    _SAMPLE_LIMIT rows per outcome, too few to actually audit hundreds of
    flagged rows by hand."""
    try:
        csv_bytes = await import_service.export_validation_csv(
            request.app.state.clients.engine, request.app.state.clients.redis, session_id
        )
    except import_service.SessionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{session_id}-validation.csv"'},
    )


@router.post(
    "/sessions/{session_id}/commit",
    response_model=import_service.CommitStatus,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[_write],
)
async def commit_session(
    request: Request, session_id: str, background_tasks: BackgroundTasks
) -> import_service.CommitStatus:
    # A real run is many thousands of sequential awaited inserts -- kicked
    # off in the background so this request returns immediately; progress
    # is polled via GET .../commit-status (same Redis-polling shape as the
    # alumni bulk-upload's upload_status.py).
    redis = request.app.state.clients.redis
    try:
        await import_service.get_session(redis, session_id)
    except import_service.SessionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    # Global mutex (app/services/course_import_lock.py): two overlapping
    # commits could each independently decide the same new CRM course
    # doesn't exist yet and both insert it -- acquired here (synchronously,
    # so a second concurrent request gets an immediate 409) and released by
    # commit_session itself once the background run finishes.
    if not await course_import_lock.acquire(redis, session_id):
        holder = await course_import_lock.holder(redis)
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"another course-import commit is already in progress (session {holder!r})",
        )

    background_tasks.add_task(
        import_service.commit_session,
        request.app.state.clients.engine,
        request.app.state.settings,
        redis,
        session_id,
    )
    return import_service.CommitStatus(status="processing")


@router.get(
    "/sessions/{session_id}/commit-status",
    response_model=import_service.CommitStatus,
    dependencies=[_read],
)
async def get_commit_status(request: Request, session_id: str) -> import_service.CommitStatus:
    return await import_service.get_commit_status(request.app.state.clients.redis, session_id)
