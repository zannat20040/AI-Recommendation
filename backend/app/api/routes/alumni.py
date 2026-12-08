from typing import Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile, status
from pydantic import BaseModel

from app.core.admin_auth import AdminUser, require_permission
from app.services import activity as activity_service
from app.services import admin_actions as admin_actions_service
from app.services import alumni as alumni_service
from app.services import alumni_intake as alumni_intake_service
from app.services import retry_sync as retry_sync_service
from app.services import search_cache
from app.services import upload_status as upload_status_service
from app.services.admin_actions import (
    AdminActionNotConfiguredError,
    AlumniProfileNotFoundError,
    DeleteAlumniProfileReport,
    PineconeDeleteError,
)
from app.services.alumni import (
    AlreadyStoredError,
    BatchNotFoundError,
    BatchStillLinkedError,
    ConfirmedProfile,
    DiscardedBatch,
    MissingRequiredFieldsError,
    NotReviewedError,
    OutcomeRequest,
    PiiInInputError,
    PurgedBatch,
    StagedBatch,
    StoredAlumni,
    StoredBatchPage,
    StoredTab,
)
from app.services.alumni_intake import BulkUploadResult
from app.services.retry_sync import (
    AlumniNotRetryableError,
    AlumniRetrySyncReport,
)
from app.services.retry_sync import (
    AlumniProfileNotFoundError as AlumniRetryProfileNotFoundError,
)
from app.services.universities import UniversityNotFoundError
from app.worker import process_alumni_zip_upload

router = APIRouter(prefix="/alumni", tags=["alumni"])

_read = Depends(require_permission("alumni:read"))


class UploadStatusResponse(BaseModel):
    status: Literal["processing", "done", "failed", "unknown"]
    batch_id: str | None = None
    error: str | None = None


class AlumniCountResponse(BaseModel):
    total: int


@router.post(
    "/bulk-upload",
    response_model=BulkUploadResult,
    status_code=status.HTTP_201_CREATED,
)
async def bulk_upload(
    request: Request,
    files: list[UploadFile],
    attempt_id: str | None = Form(None),
    password: str | None = Form(None),
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> BulkUploadResult:
    """One call = one new batch (one review per real student). Each file is
    PII-stripped deterministically BEFORE the LLM extraction pass; raw content
    is never stored. Every file gets a row, success or failure.

    `attempt_id`, if given, is a client-generated correlation token (never an
    idempotency key -- a retry with the same or a different attempt_id still
    fully re-runs and can still create a duplicate batch; see
    app/services/upload_status.py). It only lets the frontend poll
    GET /alumni/upload-status/{attempt_id} for this specific attempt if the
    connection drops before this synchronous call's response arrives.

    `password`, if given, is tried against any password-protected PDF/DOCX
    among `files` (app/services/document_text.py) -- one shared password
    for the whole call."""
    redis = request.app.state.clients.redis
    if attempt_id is not None:
        await upload_status_service.set_processing(redis, attempt_id)
    payload = [(file.filename or "upload", await file.read()) for file in files]
    try:
        result = await alumni_intake_service.bulk_upload(
            request.app.state.clients.engine,
            request.app.state.settings,
            payload,
            password=password,
            uploaded_by=user.user_id,
        )
    except Exception as exc:
        if attempt_id is not None:
            await upload_status_service.set_failed(redis, attempt_id, str(exc))
        raise
    if attempt_id is not None:
        await upload_status_service.set_done(redis, attempt_id, result.batch_id)
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_bulk_upload",
        entity_type="alumni_batch",
        entity_id=result.batch_id,
        detail=f"{len(files)} file(s)",
    )
    return result


class BulkUploadZipQueuedResponse(BaseModel):
    attempt_id: str
    status: Literal["processing"] = "processing"


@router.post(
    "/bulk-upload-zip",
    response_model=BulkUploadZipQueuedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def bulk_upload_zip(
    request: Request,
    file: UploadFile,
    attempt_id: str = Form(...),
    password: str | None = Form(None),
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> BulkUploadZipQueuedResponse:
    """One ZIP = one student's full document folder = one new batch --
    same real pipeline as /bulk-upload (this just unzips server-side
    first, see alumni_intake.bulk_upload_zip's own docstring), so uploading
    5 ZIPs means 5 separate calls to this route, each its own batch --
    mirroring /bulk-upload's own "one call = one new batch" contract
    rather than accepting N zips in one request.

    Moved off the request/response cycle (2026-10, real incident: a zip
    with several documents needing OCR/LLM extraction could take longer
    than any reverse proxy in front of this backend was willing to wait --
    the connection got cut with a client-visible error even though the
    backend kept working and the batch was created successfully anyway).
    Same real enqueue-then-poll pattern Scrape/Cutover/Purge already use,
    just reusing the EXISTING upload-status Redis record (app/services/
    upload_status.py) and its already-built polling UI instead of the
    generic GET /tasks/{id} these other actions use -- that polling code
    previously only handled "did this finish while the tab was closed
    after a reload"; it's now the primary wait, not just that fallback.
    attempt_id is required now (was optional) -- without one there would
    be nothing for the frontend to poll, unlike the old synchronous
    version where the response body alone was the whole result.

    `password`, if given (2026-10, real incident: an admin's zip tool
    AES-encrypts the whole archive before upload, for transfer safety), is
    tried at every layer this upload could be protected at -- the zip
    archive itself and any individual PDF/DOCX inside it -- see
    alumni_intake.bulk_upload_zip's own docstring. Travels through
    Celery's Redis broker as a plain task argument for the few seconds
    until the worker picks it up; never logged, never persisted."""
    redis = request.app.state.clients.redis
    await upload_status_service.set_processing(redis, attempt_id)
    zip_bytes = await file.read()
    try:
        temp_zip_path = await alumni_intake_service.stage_temp_zip(
            request.app.state.settings, zip_bytes
        )
    except Exception as exc:
        await upload_status_service.set_failed(redis, attempt_id, str(exc))
        raise
    process_alumni_zip_upload.apply_async(
        args=[attempt_id, temp_zip_path, file.filename or "upload.zip", password, user.user_id]
    )
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_bulk_upload_zip_queued",
        entity_type="alumni_batch",
        entity_id=attempt_id,
        detail=file.filename or "upload.zip",
    )
    return BulkUploadZipQueuedResponse(attempt_id=attempt_id)


# NOTE: /pending, /stored, /count, and /upload-status must stay declared
# before /{batch_id} — route matching is registration-order-based, and a
# dynamic path declared first would swallow these literal paths.
@router.get("/pending", response_model=list[StagedBatch], dependencies=[_read])
async def list_pending(request: Request) -> list[StagedBatch]:
    """Batches awaiting review or outcome mapping (stored ones drop off)."""
    return await alumni_service.list_pending(request.app.state.clients.engine)


@router.get("/stored/page", response_model=StoredBatchPage, dependencies=[_read])
async def list_stored_page(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(4, ge=1, le=100),
    tab: StoredTab = "stored",
    search: str = Query("", max_length=200),
    uploaded_by_email: str | None = Query(None, max_length=320),
) -> StoredBatchPage:
    """One page of stored batches, newest first -- tab, search and the
    uploader filter all applied in SQL, with true (uncapped) tab counts."""
    return await alumni_service.list_stored_page(
        request.app.state.clients.engine,
        page=page,
        page_size=page_size,
        tab=tab,
        search=search,
        uploaded_by_email=uploaded_by_email,
    )


@router.get("/stored", response_model=list[StagedBatch], dependencies=[_read])
async def list_stored(request: Request, limit: int = Query(20, ge=1, le=100)) -> list[StagedBatch]:
    """Recently-stored batches — lets staff find one to amend via /documents
    after a document is discovered missing post-storage."""
    return await alumni_service.list_stored(request.app.state.clients.engine, limit)


@router.get("/count", response_model=AlumniCountResponse, dependencies=[_read])
async def count_alumni(request: Request) -> AlumniCountResponse:
    """Real total of stored alumni_profiles rows -- unlike /stored's
    20-row browsing window, this is the actual count (e.g. for the sidebar
    nav badge)."""
    total = await alumni_service.count_profiles(request.app.state.clients.engine)
    return AlumniCountResponse(total=total)


@router.get(
    "/upload-status/{attempt_id}", response_model=UploadStatusResponse, dependencies=[_read]
)
async def get_upload_status(request: Request, attempt_id: str) -> UploadStatusResponse:
    """Poll target for the in-progress record bulk_upload/add_documents set
    (app/services/upload_status.py) — lets the frontend tell "still
    running" apart from "finished while the tab was away" apart from "can't
    confirm" (key expired or never existed) after a page reload interrupted
    the original request."""
    record = await upload_status_service.get_status(request.app.state.clients.redis, attempt_id)
    if record is None:
        return UploadStatusResponse(status="unknown")
    return UploadStatusResponse(**record)


@router.get("/{batch_id}", response_model=StagedBatch, dependencies=[_read])
async def get_batch(request: Request, batch_id: str) -> StagedBatch:
    try:
        return await alumni_service.get_batch(request.app.state.clients.engine, batch_id)
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.delete("/batch/{batch_id}", response_model=DiscardedBatch)
async def discard_batch(
    request: Request,
    batch_id: str,
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> DiscardedBatch:
    """Discard a batch that hasn't been mapped to an outcome yet — a hard
    delete (alumni_staging rows cascade automatically), never the flag-first
    pattern used elsewhere. Blocked with 409 for a batch that's already
    stored (or was ever stored, even if since reopened for a late append)."""
    try:
        result = await alumni_service.discard_batch(request.app.state.clients.engine, batch_id)
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except AlreadyStoredError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_batch_discarded",
        entity_type="alumni_batch",
        entity_id=batch_id,
        detail=f"{result.documents_deleted} document(s) deleted",
    )
    return result


@router.delete("/batch/{batch_id}/purge", response_model=PurgedBatch)
async def purge_batch(
    request: Request,
    batch_id: str,
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> PurgedBatch:
    """Permanently discard a batch stuck in the one terminal state
    discard_batch() can never reach: stored, then its profile hard-deleted.
    Blocked with 409 while a profile is still linked — delete that profile
    first (DELETE /alumni/{alumni_id}), then purge the batch."""
    try:
        result = await alumni_service.purge_alumni_batch(request.app.state.clients.engine, batch_id)
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except BatchStillLinkedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_batch_purged",
        entity_type="alumni_batch",
        entity_id=batch_id,
        detail=f"{result.documents_deleted} document(s) deleted",
    )
    return result


@router.post(
    "/{batch_id}/documents",
    response_model=StagedBatch,
    status_code=status.HTTP_201_CREATED,
)
async def add_documents(
    request: Request,
    batch_id: str,
    files: list[UploadFile],
    password: str | None = Form(None),
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> StagedBatch:
    """Append late files to a batch at any review stage — including after
    it's been reviewed or stored, which reopens it for amendment rather than
    creating a duplicate record.

    Tracks in-progress state under attempt_id = batch_id (already known
    before this slow call starts, unlike bulk_upload) so
    GET /alumni/upload-status/{batch_id} can tell "still running" apart from
    "finished while the tab was away" after a page reload — see
    app/services/upload_status.py. Note: two concurrent add_documents calls
    against the SAME batch share this one status key; whichever call's
    terminal write lands last wins. Accepted limitation, not fixed here.

    `password`, if given, is tried against any password-protected PDF/DOCX
    among `files` — same mechanism as /bulk-upload's own password field."""
    redis = request.app.state.clients.redis
    await upload_status_service.set_processing(redis, batch_id)
    payload = [(file.filename or "upload", await file.read()) for file in files]
    try:
        result = await alumni_intake_service.add_documents(
            request.app.state.clients.engine,
            request.app.state.settings,
            batch_id,
            payload,
            password=password,
        )
    except BatchNotFoundError as exc:
        await upload_status_service.set_failed(redis, batch_id, str(exc))
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except Exception as exc:
        await upload_status_service.set_failed(redis, batch_id, str(exc))
        raise
    await upload_status_service.set_done(redis, batch_id, batch_id)
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_documents_added",
        entity_type="alumni_batch",
        entity_id=batch_id,
        detail=f"{len(files)} file(s)",
    )
    return result


@router.post("/{batch_id}/remerge", response_model=StagedBatch)
async def remerge_batch(
    request: Request,
    batch_id: str,
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> StagedBatch:
    """Retry the pass-3 AI merge (bulk_upload/add_documents run it
    automatically; use this when merge_error is set and the automatic run
    failed) — re-runs and re-persists it over the batch's current documents."""
    try:
        result = await alumni_intake_service.remerge_batch(
            request.app.state.clients.engine, request.app.state.settings, batch_id
        )
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_batch_remerged",
        entity_type="alumni_batch",
        entity_id=batch_id,
    )
    return result


@router.post("/{batch_id}/review", response_model=StagedBatch)
async def review(
    request: Request,
    batch_id: str,
    profile: ConfirmedProfile,
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> StagedBatch:
    """Review Modal confirmation: the staff-corrected profile becomes canonical."""
    try:
        result = await alumni_service.save_review(
            request.app.state.clients.engine, batch_id, profile
        )
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PiiInInputError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except MissingRequiredFieldsError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"reasons": exc.reasons, "message": str(exc)},
        ) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_batch_reviewed",
        entity_type="alumni_batch",
        entity_id=batch_id,
    )
    return result


@router.post("/{batch_id}/outcome", response_model=StoredAlumni)
async def outcome(
    request: Request,
    batch_id: str,
    payload: OutcomeRequest,
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> StoredAlumni:
    """Outcome mapping — finalizes the record: AI story from the confirmed
    profile, full row to Postgres (amended in place if this batch was already
    stored once), alumni_id + embedding only to Pinecone."""
    try:
        result = await alumni_service.map_outcome(
            request.app.state.clients.engine,
            request.app.state.settings,
            batch_id,
            payload,
        )
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except NotReviewedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except MissingRequiredFieldsError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"reasons": exc.reasons, "message": str(exc)},
        ) from exc
    except AlreadyStoredError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except PiiInInputError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    # a new precedent: searches cached before it existed must not keep serving
    await search_cache.invalidate_all(request.app.state.clients.redis)
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_outcome_stored",
        entity_type="alumni_profile",
        entity_id=result.alumni_id,
        detail=f"{result.enrolled_course} at {result.master_university_id}",
    )
    return result


@router.delete("/{alumni_id}", response_model=DeleteAlumniProfileReport)
async def delete_alumni_profile(
    request: Request,
    alumni_id: str,
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> DeleteAlumniProfileReport:
    """Delete Alumni Profile — an immediate hard delete for a right-to-erasure
    request, never the flag-first pattern used elsewhere. Pinecone vector
    deleted and fetch-back confirmed first; only then the alumni_profiles
    row (and any batch's link to it) in Postgres."""
    try:
        result = await admin_actions_service.delete_alumni_profile(
            request.app.state.clients.engine, request.app.state.settings, alumni_id
        )
    except AlumniProfileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except AdminActionNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except PineconeDeleteError as exc:
        # the fetch-back confirmation failed — nothing was touched in Postgres
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    # a withdrawn precedent: cached results may still be built on it
    await search_cache.invalidate_all(request.app.state.clients.redis)
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_profile_deleted",
        entity_type="alumni_profile",
        entity_id=alumni_id,
    )
    return result


@router.post("/{alumni_id}/retry-sync", response_model=AlumniRetrySyncReport)
async def retry_alumni_sync(
    request: Request,
    alumni_id: str,
    user: AdminUser = Depends(require_permission("alumni:write")),
) -> AlumniRetrySyncReport:
    """Retry Pinecone Sync for one orphaned alumni profile -- re-embeds and
    re-upserts its already-stored raw_success_story_text. Rejects anything
    where delete_initiated_at is set (a delete_alumni_profile() call already
    removed this row's real vector before its Postgres step failed --
    retrying would resurrect a profile mid-deletion)."""
    try:
        result = await retry_sync_service.retry_alumni_sync(
            request.app.state.clients.engine, request.app.state.settings, alumni_id
        )
    except AlumniRetryProfileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except AlumniNotRetryableError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    # a re-synced profile becomes matchable again
    await search_cache.invalidate_all(request.app.state.clients.redis)
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "alumni_retry_synced",
        entity_type="alumni_profile",
        entity_id=alumni_id,
    )
    return result
