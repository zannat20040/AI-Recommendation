from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, status
from pydantic import ValidationError

from app.services.student_submissions import (
    NoDocumentsError,
    ReviewSubmissionRequest,
    SubmissionNotFoundError,
    SubmitDocumentsMetadata,
    SubmitDocumentsResponse,
)
from app.services.student_submissions import review_submission as review_submission_service
from app.services.student_submissions import submit_documents as submit_documents_service
from app.services.widget import StudentProfilePayload, WidgetSubmissionResponse, classify_profile

router = APIRouter(prefix="/widget", tags=["widget"])


@router.post("/submit-profile", response_model=WidgetSubmissionResponse)
async def submit_profile(payload: StudentProfilePayload) -> WidgetSubmissionResponse:
    """Stage 1 only (roadmap.md Sprint 6): classifies the profile into the
    combined category matrix. Stage 2 (Sprint 7) runs the actual search
    and isn't implemented yet."""
    return classify_profile(payload)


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
