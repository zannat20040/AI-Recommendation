from uuid import uuid4

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, EmailStr, ValidationError

from app.services.file_storage import FileRejectedError, FileStorageNotConfiguredError
from app.services.rate_limit import (
    REQUEST_REPORT_LIMIT,
    REQUEST_REPORT_WINDOW_SECONDS,
    SUBMIT_DOCUMENTS_LIMIT,
    SUBMIT_DOCUMENTS_WINDOW_SECONDS,
    SUBMIT_PROFILE_LIMIT,
    SUBMIT_PROFILE_WINDOW_SECONDS,
    rate_limiter,
)
from app.services.report_access import resolve_report_token
from app.services.report_pdf import render_match_report_pdf
from app.services.student_submission_admin import get_latest_ai_response
from app.services.student_submission_contact import update_contact_email
from app.services.student_submissions import (
    STUDENT_MAX_FILES,
    STUDENT_MAX_TOTAL_UPLOAD_BYTES,
    NoDocumentsError,
    ReviewSubmissionRequest,
    SubmissionNotFoundError,
    SubmitDocumentsMetadata,
    SubmitDocumentsResponse,
    TooManyFilesError,
    UploadTooLargeError,
    persist_chat_submission,
)
from app.services.student_submissions import review_submission as review_submission_service
from app.services.student_submissions import submit_documents as submit_documents_service
from app.services.widget import StudentProfilePayload, WidgetSubmissionResponse, classify_profile
from app.worker import send_match_report

router = APIRouter(prefix="/widget", tags=["widget"])

# Named module-level dependency (see matching.py's own matching_search_rate_limit
# for the same reasoning) so tests can target this exact object via
# app.dependency_overrides -- conftest.py's default bypass and
# test_rate_limit.py's explicit opt-out both rely on this.
submit_documents_rate_limit = rate_limiter(
    "submit_documents", SUBMIT_DOCUMENTS_LIMIT, SUBMIT_DOCUMENTS_WINDOW_SECONDS
)
submit_profile_rate_limit = rate_limiter(
    "submit_profile", SUBMIT_PROFILE_LIMIT, SUBMIT_PROFILE_WINDOW_SECONDS
)


@router.post(
    "/submit-profile",
    response_model=WidgetSubmissionResponse,
    dependencies=[Depends(submit_profile_rate_limit)],
)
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


@router.post(
    "/submit-documents",
    response_model=SubmitDocumentsResponse,
    dependencies=[Depends(submit_documents_rate_limit)],
)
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

    # refuse before loading anything into memory
    if len(files) > STUDENT_MAX_FILES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(TooManyFilesError(len(files))))
    total_bytes = sum(file.size or 0 for file in files)
    if total_bytes > STUDENT_MAX_TOTAL_UPLOAD_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE, str(UploadTooLargeError(total_bytes))
        )
    payload = [(file.filename or "upload", await file.read()) for file in files]
    try:
        return await submit_documents_service(
            request.app.state.clients.engine,
            request.app.state.settings,
            request.app.state.clients.redis,
            payload,
            parsed_metadata,
        )
    except NoDocumentsError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except UploadTooLargeError as exc:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(exc)) from exc
    except FileStorageNotConfiguredError as exc:
        # The CRM upload API (or R2, if file_storage_provider="r2") is the
        # only storage backend for real documents -- see
        # student_submissions.py's own _upload_document docstring for why
        # this fails loudly rather than silently accepting a submission
        # with nothing for storage_path to point at.
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except FileRejectedError as exc:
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


# ── email-gated full report (2026-10, replacing the Sprint 8/9.x OTP-
# unlock flow) -- public, unauthenticated, same trust boundary as the
# routes above ──────────────────────────────


class RequestReportBody(BaseModel):
    email: EmailStr


class RequestReportResponse(BaseModel):
    queued: bool
    detail: str


request_report_rate_limit = rate_limiter(
    "request_report", REQUEST_REPORT_LIMIT, REQUEST_REPORT_WINDOW_SECONDS
)


@router.post(
    "/submissions/{submission_id}/request-report",
    response_model=RequestReportResponse,
    dependencies=[Depends(request_report_rate_limit)],
)
async def request_report(
    request: Request, submission_id: str, payload: RequestReportBody
) -> RequestReportResponse:
    """Saves/overwrites the contact email on file, then enqueues a Celery
    task (app.worker.send_match_report) that reads the already-persisted
    full-depth MatchResult (student_submission_ai_responses, written
    unconditionally by /matching/search regardless of depth shown), renders
    it as a PDF, and emails a download link -- never an attachment, since
    the only email provider that actually delivers to real students today
    (EmailJS) has no attachment support on its free tier. Returns
    immediately; the real work happens in the background, same "respond
    fast, do the slow I/O after" shape as submit-profile's own
    BackgroundTask, just via Celery since this is genuinely slow (PDF
    render + an outbound email call) rather than a cheap DB write."""
    try:
        await update_contact_email(request.app.state.clients.engine, submission_id, payload.email)
    except SubmissionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    send_match_report.apply_async(args=[submission_id])
    return RequestReportResponse(
        queued=True, detail="Your full report is on its way -- check your email shortly."
    )


@router.get("/reports/{token}")
async def get_report(request: Request, token: str) -> Response:
    """Serves the PDF a report-ready email links to. Token-gated (Redis,
    report_access.py -- a week-long opaque link, same pattern as
    password_reset.py's own token, except GET not GETDEL since a report
    link may legitimately be opened more than once). Always rendered
    fresh, never cached -- same convention as course_pdf.py's own
    download route; the underlying data is immutable once persisted, so
    caching the bytes would only save cheap CPU at the cost of a new
    binary-storage lifecycle."""
    clients = request.app.state.clients
    submission_id = await resolve_report_token(clients.redis, token)
    if submission_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "this report link is invalid or has expired")
    result = await get_latest_ai_response(clients.engine, submission_id)
    if result is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "no report data is available for this submission"
        )
    pdf_bytes = render_match_report_pdf(result)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="university-recommendations.pdf"'},
    )
