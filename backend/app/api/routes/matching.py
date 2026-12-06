import asyncio
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status

from app.services.matching import MatchResult, search, select_depth
from app.services.rate_limit import (
    MATCHING_SEARCH_LIMIT,
    MATCHING_SEARCH_WINDOW_SECONDS,
    rate_limiter,
)
from app.services.student_submission_admin import persist_ai_response
from app.services.widget import StudentProfilePayload

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/matching", tags=["matching"])

# A named module-level dependency (rather than an inline Depends(rate_limiter(...))
# closure) so tests can target this exact object via app.dependency_overrides --
# see tests/conftest.py's own default bypass and tests/test_rate_limit.py's
# explicit opt-out for the handful of tests that need it really enforced.
matching_search_rate_limit = rate_limiter(
    "matching_search", MATCHING_SEARCH_LIMIT, MATCHING_SEARCH_WINDOW_SECONDS
)


@router.post(
    "/search",
    response_model=MatchResult,
    dependencies=[Depends(matching_search_rate_limit)],
)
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

    Public depth (2026-10, replacing the OTP-unlock gate that used to
    live here): every real candidate is always shown, at the SHALLOW
    depth (select_depth(result, "shallow")) -- no locking, no hidden
    candidates. The persisted row (above) is always the full, un-redacted
    `result`, same as before -- a student who later requests the full
    report (POST /widget/submissions/{id}/request-report) gets it
    rendered from that same persisted full-depth row, with no
    recomputation needed. The CRM's own live-invoke route
    (POST /crm/matches) gets full depth directly instead."""
    clients = request.app.state.clients
    settings = request.app.state.settings
    try:
        async with asyncio.timeout(settings.matching_search_timeout_seconds):
            result = await search(clients.engine, settings, clients.redis, payload)
    except TimeoutError:
        logger.warning(
            "matching search timed out after %.0fs", settings.matching_search_timeout_seconds
        )
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT,
            "The search took too long. Please try again.",
        ) from None
    if payload.submission_id is not None:
        background_tasks.add_task(
            persist_ai_response,
            clients.engine,
            payload.submission_id,
            result.model_dump_json(),
        )
    return select_depth(result, "shallow")
