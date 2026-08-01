from fastapi import APIRouter, BackgroundTasks, Request

from app.services import otp
from app.services.matching import MatchResult, search
from app.services.student_submissions import persist_ai_response
from app.services.widget import StudentProfilePayload

router = APIRouter(prefix="/matching", tags=["matching"])


@router.post("/search", response_model=MatchResult)
async def search_matches(
    request: Request, payload: StudentProfilePayload, background_tasks: BackgroundTasks
) -> MatchResult:
    """Sprint 7, Stage 2 of the matching engine. Called after the widget's
    Stage 1 (POST /widget/submit-profile or the review-submission
    equivalent) returns status="classified" -- a separate endpoint rather
    than folded into Stage 1's response, since Stage 1 is fast/pure/no I/O
    and this is not (Postgres + Pinecone + an LLM call).

    Admin lead-visibility Phase 1 (2026-07-31): search()'s own real
    return value is completely unchanged -- this route fires a
    BackgroundTask (runs only AFTER the response below is already sent)
    to persist the full real MatchResult as JSON, linked to
    payload.submission_id when the widget provided one (it always does,
    once it has one -- see /widget/submit-profile and the review-
    submission flow). None (e.g. a request that skipped Stage 1 somehow)
    means nothing to link it to, so nothing is persisted -- this route's
    own real response is never affected either way.

    Email-OTP unlock (Sprint 8/9.x, HARD BOUNDARY, 2026-08-01 design
    decision): the persist_ai_response BackgroundTask above is scheduled
    on the real, un-redacted `result` -- BEFORE otp.is_verified is ever
    checked, and completely unconditional on its outcome. Nothing below
    this point can affect what was just queued: the admin /records page
    and the approved-recommendations corpus both read
    student_submission_ai_responses directly and must see the full result
    immediately, regardless of whether this student has verified their
    email yet. The lock only ever shapes a separate COPY built afterward,
    for THIS response's own JSON body -- never the persisted row."""
    clients = request.app.state.clients
    result = await search(clients.engine, request.app.state.settings, clients.redis, payload)
    if payload.submission_id is not None:
        background_tasks.add_task(
            persist_ai_response,
            clients.engine,
            payload.submission_id,
            result.model_dump_json(),
        )
        await otp.cache_full_result(clients.redis, payload.submission_id, result)
        if not await otp.is_verified(clients.redis, payload.submission_id):
            background_tasks.add_task(
                otp.maybe_send_initial_code,
                clients.redis,
                request.app.state.settings,
                payload.submission_id,
                payload.email,
            )
            return otp.redact_for_lock(result)
    return result
