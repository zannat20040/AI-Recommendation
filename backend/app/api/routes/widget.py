from uuid import uuid4

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from pydantic import ValidationError

from app.services import otp
from app.services.file_storage import FileRejectedError, FileStorageNotConfiguredError
from app.services.matching import MatchResult
from app.services.otp import ResendOtpResponse, VerifyOtpRequest, VerifyOutcome
from app.services.rate_limit import (
    SUBMIT_DOCUMENTS_LIMIT,
    SUBMIT_DOCUMENTS_WINDOW_SECONDS,
    SUBMIT_PROFILE_LIMIT,
    SUBMIT_PROFILE_WINDOW_SECONDS,
    rate_limiter,
)
from app.services.student_submission_contact import (
    ChangeContactEmailRequest,
    get_contact_email,
    update_contact_email,
)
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


# ── email-OTP unlock (Sprint 8/9.x) -- public, unauthenticated, same trust
# boundary as the routes above ──────────────────────────────


@router.post("/submissions/{submission_id}/verify-otp", response_model=MatchResult)
async def verify_otp(
    request: Request, submission_id: str, payload: VerifyOtpRequest
) -> MatchResult:
    """Real server-side unlock (Option A, not a cosmetic CSS blur): success
    returns the FULL, un-redacted MatchResult that /matching/search already
    cached (otp.cache_full_result) when this submission's result was first
    computed -- no recomputation, no second search() call. A wrong or
    expired code is a 422 with a small structured detail (see otp.py's own
    docstring for why "too many attempts" and "genuinely expired" are
    reported identically, and why the exact attempts-remaining count is
    withheld until 2+ wrong tries)."""
    clients = request.app.state.clients
    result = await otp.verify_code(clients.redis, submission_id, payload.code)
    if result.outcome == VerifyOutcome.EXPIRED:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"code": "expired"})
    if result.outcome == VerifyOutcome.WRONG:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "wrong", "attempts_remaining": result.attempts_remaining},
        )
    full_result = await otp.get_full_result(clients.redis, submission_id)
    if full_result is None:
        # verified, but the 24h result cache already expired (or Redis lost
        # it) -- a real, if rare, gap: the student's own data was never at
        # risk (student_submission_ai_responses has it unconditionally), but
        # there's nothing left here to reveal without a fresh /matching/search.
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "verified, but no cached result remains for this submission -- please search again",
        )
    return full_result


@router.post("/submissions/{submission_id}/resend-otp", response_model=ResendOtpResponse)
async def resend_otp(request: Request, submission_id: str) -> ResendOtpResponse:
    """Always sends to the email already on file (get_contact_email) --
    never a caller-supplied address, so this endpoint can't be used to spam
    an arbitrary inbox. Rate-limited by otp.py's own cooldown/daily-limit
    bookkeeping; a blocked resend is still a 200 (sent=False + a plain
    detail message), not an error -- this is normal, expected user-facing
    state, not a failure."""
    clients = request.app.state.clients
    try:
        email = await get_contact_email(clients.engine, submission_id)
    except SubmissionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    outcome = await otp.resend_code(clients.redis, request.app.state.settings, submission_id, email)
    if outcome == otp.SendOutcome.SENT:
        return ResendOtpResponse(sent=True, detail="A new code has been sent.")
    if outcome == otp.SendOutcome.RESEND_LIMIT_REACHED:
        return ResendOtpResponse(
            sent=False, detail="Too many codes requested today. Please try again tomorrow."
        )
    return ResendOtpResponse(
        sent=False, detail="Please wait a moment before requesting another code."
    )


@router.patch("/submissions/{submission_id}/contact-email", response_model=ResendOtpResponse)
async def change_contact_email(
    request: Request, submission_id: str, payload: ChangeContactEmailRequest
) -> ResendOtpResponse:
    """Instant DB update, then a fresh code dispatched to the NEW address --
    any code already sent to the old one is invalidated first (otp.invalidate_code)
    so it can never verify the new address. Bypasses the resend cooldown
    (see otp.resend_code_for_new_email's own docstring) but not the daily
    resend limit."""
    clients = request.app.state.clients
    try:
        await update_contact_email(clients.engine, submission_id, payload.email)
    except SubmissionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await otp.invalidate_code(clients.redis, submission_id)
    outcome = await otp.resend_code_for_new_email(
        clients.redis, request.app.state.settings, submission_id, payload.email
    )
    if outcome == otp.SendOutcome.RESEND_LIMIT_REACHED:
        return ResendOtpResponse(
            sent=False,
            detail="Email updated, but too many codes requested today -- try again tomorrow.",
        )
    return ResendOtpResponse(sent=True, detail="Email updated. A new code has been sent.")
