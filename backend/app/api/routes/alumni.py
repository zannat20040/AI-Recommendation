from fastapi import APIRouter, HTTPException, Request, UploadFile, status

from app.services import alumni as alumni_service
from app.services.alumni import (
    AlreadyStoredError,
    BulkUploadResult,
    ConfirmedProfile,
    NotReviewedError,
    OutcomeRequest,
    PiiInInputError,
    StagedUpload,
    StoredAlumni,
    StoryGenerationError,
    UploadNotFoundError,
)
from app.services.universities import UniversityNotFoundError

router = APIRouter(prefix="/alumni", tags=["alumni"])


@router.post("/bulk-upload", response_model=BulkUploadResult, status_code=status.HTTP_201_CREATED)
async def bulk_upload(request: Request, files: list[UploadFile]) -> BulkUploadResult:
    """Batch upload of alumni documents (.pdf/.txt/.docx). Each file is PII-stripped
    deterministically BEFORE the LLM extraction pass; raw content is never stored."""
    payload = [(file.filename or "upload", await file.read()) for file in files]
    return await alumni_service.bulk_upload(
        request.app.state.clients.engine, request.app.state.settings, payload
    )


@router.get("/pending", response_model=list[StagedUpload])
async def list_pending(request: Request) -> list[StagedUpload]:
    """Uploads awaiting review or outcome mapping (stored ones drop off)."""
    return await alumni_service.list_pending(request.app.state.clients.engine)


@router.get("/{upload_id}", response_model=StagedUpload)
async def get_upload(request: Request, upload_id: str) -> StagedUpload:
    try:
        return await alumni_service.get_upload(request.app.state.clients.engine, upload_id)
    except UploadNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/{upload_id}/review", response_model=StagedUpload)
async def review(request: Request, upload_id: str, profile: ConfirmedProfile) -> StagedUpload:
    """Review Modal confirmation: the staff-corrected profile becomes canonical."""
    try:
        return await alumni_service.save_review(
            request.app.state.clients.engine, upload_id, profile
        )
    except UploadNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PiiInInputError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.post("/{upload_id}/outcome", response_model=StoredAlumni)
async def outcome(request: Request, upload_id: str, payload: OutcomeRequest) -> StoredAlumni:
    """Outcome mapping — finalizes the record: AI story from the confirmed
    profile, full row to Postgres, alumni_id + embedding only to Pinecone."""
    try:
        return await alumni_service.map_outcome(
            request.app.state.clients.engine,
            request.app.state.settings,
            upload_id,
            payload,
        )
    except UploadNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except NotReviewedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except AlreadyStoredError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except PiiInInputError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except StoryGenerationError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
