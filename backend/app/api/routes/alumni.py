from fastapi import APIRouter, HTTPException, Request, UploadFile, status

from app.services import admin_actions as admin_actions_service
from app.services import alumni as alumni_service
from app.services.admin_actions import (
    AdminActionNotConfiguredError,
    AlumniProfileNotFoundError,
    DeleteAlumniProfileReport,
    PineconeDeleteError,
)
from app.services.alumni import (
    AlreadyStoredError,
    BatchNotFoundError,
    BulkUploadResult,
    ConfirmedProfile,
    DiscardedBatch,
    MissingRequiredFieldsError,
    NotReviewedError,
    OutcomeRequest,
    PiiInInputError,
    StagedBatch,
    StoredAlumni,
    StoryGenerationError,
)
from app.services.universities import UniversityNotFoundError

router = APIRouter(prefix="/alumni", tags=["alumni"])


@router.post("/bulk-upload", response_model=BulkUploadResult, status_code=status.HTTP_201_CREATED)
async def bulk_upload(request: Request, files: list[UploadFile]) -> BulkUploadResult:
    """One call = one new batch (one review per real student). Each file is
    PII-stripped deterministically BEFORE the LLM extraction pass; raw content
    is never stored. Every file gets a row, success or failure."""
    payload = [(file.filename or "upload", await file.read()) for file in files]
    return await alumni_service.bulk_upload(
        request.app.state.clients.engine, request.app.state.settings, payload
    )


# NOTE: /pending and /stored must stay declared before /{batch_id} — route
# matching is registration-order-based, and a dynamic path declared first
# would swallow both literal paths.
@router.get("/pending", response_model=list[StagedBatch])
async def list_pending(request: Request) -> list[StagedBatch]:
    """Batches awaiting review or outcome mapping (stored ones drop off)."""
    return await alumni_service.list_pending(request.app.state.clients.engine)


@router.get("/stored", response_model=list[StagedBatch])
async def list_stored(request: Request, limit: int = 20) -> list[StagedBatch]:
    """Recently-stored batches — lets staff find one to amend via /documents
    after a document is discovered missing post-storage."""
    return await alumni_service.list_stored(request.app.state.clients.engine, limit)


@router.get("/{batch_id}", response_model=StagedBatch)
async def get_batch(request: Request, batch_id: str) -> StagedBatch:
    try:
        return await alumni_service.get_batch(request.app.state.clients.engine, batch_id)
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.delete("/batch/{batch_id}", response_model=DiscardedBatch)
async def discard_batch(request: Request, batch_id: str) -> DiscardedBatch:
    """Discard a batch that hasn't been mapped to an outcome yet — a hard
    delete (alumni_staging rows cascade automatically), never the flag-first
    pattern used elsewhere. Blocked with 409 for a batch that's already
    stored (or was ever stored, even if since reopened for a late append)."""
    try:
        return await alumni_service.discard_batch(request.app.state.clients.engine, batch_id)
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except AlreadyStoredError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post(
    "/{batch_id}/documents", response_model=StagedBatch, status_code=status.HTTP_201_CREATED
)
async def add_documents(request: Request, batch_id: str, files: list[UploadFile]) -> StagedBatch:
    """Append late files to a batch at any review stage — including after
    it's been reviewed or stored, which reopens it for amendment rather than
    creating a duplicate record."""
    payload = [(file.filename or "upload", await file.read()) for file in files]
    try:
        return await alumni_service.add_documents(
            request.app.state.clients.engine, request.app.state.settings, batch_id, payload
        )
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/{batch_id}/remerge", response_model=StagedBatch)
async def remerge_batch(request: Request, batch_id: str) -> StagedBatch:
    """Retry the pass-3 AI merge (bulk_upload/add_documents run it
    automatically; use this when merge_error is set and the automatic run
    failed) — re-runs and re-persists it over the batch's current documents."""
    try:
        return await alumni_service.remerge_batch(
            request.app.state.clients.engine, request.app.state.settings, batch_id
        )
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/{batch_id}/review", response_model=StagedBatch)
async def review(request: Request, batch_id: str, profile: ConfirmedProfile) -> StagedBatch:
    """Review Modal confirmation: the staff-corrected profile becomes canonical."""
    try:
        return await alumni_service.save_review(request.app.state.clients.engine, batch_id, profile)
    except BatchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PiiInInputError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except MissingRequiredFieldsError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"reasons": exc.reasons, "message": str(exc)},
        ) from exc


@router.post("/{batch_id}/outcome", response_model=StoredAlumni)
async def outcome(request: Request, batch_id: str, payload: OutcomeRequest) -> StoredAlumni:
    """Outcome mapping — finalizes the record: AI story from the confirmed
    profile, full row to Postgres (amended in place if this batch was already
    stored once), alumni_id + embedding only to Pinecone."""
    try:
        return await alumni_service.map_outcome(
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
    except StoryGenerationError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc


@router.delete("/{alumni_id}", response_model=DeleteAlumniProfileReport)
async def delete_alumni_profile(request: Request, alumni_id: str) -> DeleteAlumniProfileReport:
    """Delete Alumni Profile — an immediate hard delete for a right-to-erasure
    request, never the flag-first pattern used elsewhere. Pinecone vector
    deleted and fetch-back confirmed first; only then the alumni_profiles
    row (and any batch's link to it) in Postgres."""
    try:
        return await admin_actions_service.delete_alumni_profile(
            request.app.state.clients.engine, request.app.state.settings, alumni_id
        )
    except AlumniProfileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except AdminActionNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except PineconeDeleteError as exc:
        # the fetch-back confirmation failed — nothing was touched in Postgres
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
