from uuid import uuid4

from fastapi import (
    APIRouter,
    BackgroundTasks,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from pydantic import ValidationError

from app.services.student_submissions import (
    NoDocumentsError,
    ReviewSubmissionRequest,
    SubmissionNotFoundError,
    SubmitDocumentsMetadata,
    SubmitDocumentsResponse,
    persist_chat_submission,
)
from app.services.student_submissions import review_submission as review_submission_service
from app.services.student_submissions import submit_documents as submit_documents_service
from app.services.widget import StudentProfilePayload, WidgetSubmissionResponse, classify_profile

router = APIRouter(prefix="/widget", tags=["widget"])


@router.post("/submit-profile", response_model=WidgetSubmissionResponse)
async def submit_profile(
    request: Request, payload: StudentProfilePayload, background_tasks: BackgroundTasks
) -> WidgetSubmissionResponse:
    """Stage 1 only (roadmap.md Sprint 6): classifies the profile into the
    combined category matrix. Stage 2 (Sprint 7) runs the actual search
    and isn't implemented yet.

    Admin lead-visibility Phase 1 (2026-07-31): the chat flow previously
    had ZERO persistence (confirmed real finding). classify_profile()
    itself is UNCHANGED -- still a pure function, zero new params, zero
    I/O -- this route generates the real submission_id synchronously
    (cheap, no I/O) and schedules the actual write as a FastAPI
    BackgroundTask, which Starlette only runs AFTER this response has
    already been sent to the student. Persisted regardless of
    status=="incomplete" vs "classified", same "always persist, a real
    lead either way" principle submit_documents() already applies."""
    result = classify_profile(payload)
    submission_id = f"sub-{uuid4().hex[:12]}"
    background_tasks.add_task(
        persist_chat_submission, request.app.state.clients.engine, submission_id, payload
    )
    return result.model_copy(update={"submission_id": submission_id})


@router.post("/submit-documents", response_model=SubmitDocumentsResponse)
async def submit_documents(
    request: Request,
    files: list[UploadFile] = File(...),
    metadata: str = Form(
        ...,
        description=(
            "JSON-encoded SubmitDocumentsMetadata: name, email, phone, "
            "consent_to_contact, cgpa_scale, desired_degree_level, desired_course, "
            "budget_annual_gbp, preferred_countries, intake_preference"
        ),
    ),
) -> SubmitDocumentsResponse:
    """Student document-upload pipeline, Phase 1: redact -> Pass 2 extract
    -> Pass 3 merge (reused as-is from the alumni pipeline, synchronous --
    no staff-review batch/state-machine) -> Stage 1 classification
    (classify_profile, unchanged). Always persists across all four
    student_submission* tables regardless of consent or classification
    outcome; student_submission_recommendations stays empty (Phase 2).
    Public, unauthenticated -- this is the one route in this pipeline
    meant to be called directly from the browser."""
    try:
        parsed_metadata = SubmitDocumentsMetadata.model_validate_json(metadata)
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    payload = [(file.filename or "upload", await file.read()) for file in files]
    try:
        return await submit_documents_service(
            request.app.state.clients.engine,
            request.app.state.settings,
            payload,
            parsed_metadata,
        )
    except NoDocumentsError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.patch("/submissions/{submission_id}/review", response_model=WidgetSubmissionResponse)
async def review_submission(
    request: Request, submission_id: str, payload: ReviewSubmissionRequest
) -> WidgetSubmissionResponse:
    """Finalizes the document-upload review screen: the student's
    corrected/completed values overwrite submit_documents()'s raw
    extraction and get reclassified. Public, unauthenticated -- same
    trust boundary as submit-documents itself (the same browser session
    continuing its own just-created submission). NOT the same route as
    /submissions/{id}/verify in student_submissions.py, which IS behind
    the CRM/admin shared-secret gate."""
    try:
        return await review_submission_service(
            request.app.state.clients.engine, submission_id, payload
        )
    except SubmissionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
