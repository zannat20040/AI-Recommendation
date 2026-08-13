"""The locked-result side of the widget's email-OTP gate (app/services/
otp.py): caching the full, un-redacted MatchResult so it can be released
once verified, and redacting it for an unverified student's HTTP response
in the meantime.

Fail-CLOSED on a Redis error, same posture as otp.py's own code/verify
bookkeeping (see that module's docstring) -- a Redis outage here means the
verify endpoint has nothing to reveal until the next /matching/search call
repopulates this cache, never a silent leak of the full result.
"""

from __future__ import annotations

import logging

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.services.matching import MatchResult

logger = logging.getLogger(__name__)

RESULT_CACHE_TTL_SECONDS = 24 * 60 * 60


def _result_key(submission_id: str) -> str:
    return f"otp:{submission_id}:result"


async def cache_full_result(redis: Redis, submission_id: str, result: MatchResult) -> None:
    """Called unconditionally alongside persist_ai_response, on the real
    un-redacted `result` -- see the /matching/search route's own comment for
    why this call happens before any lock check, not in response to one."""
    try:
        await redis.set(
            _result_key(submission_id), result.model_dump_json(), ex=RESULT_CACHE_TTL_SECONDS
        )
    except RedisError:
        logger.warning(
            "Caching full result failed for submission %r (Redis unavailable?) -- "
            "the verify endpoint will have nothing to reveal until the next "
            "/matching/search call repopulates this cache",
            submission_id,
            exc_info=True,
        )


async def get_full_result(redis: Redis, submission_id: str) -> MatchResult | None:
    try:
        raw = await redis.get(_result_key(submission_id))
    except RedisError:
        logger.warning(
            "Fetching full result failed for submission %r (Redis unavailable?)",
            submission_id,
            exc_info=True,
        )
        return None
    if raw is None:
        return None
    return MatchResult.model_validate_json(raw)


def redact_for_lock(result: MatchResult) -> MatchResult:
    """Pure function, no Redis -- a redacted COPY of `result` for an
    unverified student's HTTP response only. Never mutates `result` itself:
    by the time this is ever called, the real `result` has already been
    queued for persistence and cached in full (see the route's own call
    order) -- this only shapes what goes out over the wire from here on.

    Visible: opening_message, `message` (plain status text, not "advice"),
    and the #1 ranked candidate IN FULL -- rank/university_name/
    meets_threshold/source AND its real justification (2026-08-02 design
    change: justification used to also be blanked here, matching the
    original "bare metadata only" spec for the visible candidate; a real,
    confirmed bug report showed that blank string rendering as the
    client's OWN unrelated "Details unavailable for this match right now"
    fallback (MatchResults.tsx's CandidateCard, written for a genuinely
    failed extraction) read as "we have no data" when real data existed
    and was simply being withheld -- deliberately changed to show it for
    real now). apply_url stays stripped -- "Apply now" is still real,
    actionable value reserved for after verification, not asked to change.
    Everything else that constitutes the actual counsellor-grade content --
    every candidate beyond #1 (in full, including its justification),
    closing_advice, improvement_advice, data_quality_note -- is still
    stripped or truncated, never sent."""
    visible = result.ranked_candidates[:1]
    hidden_count = len(result.ranked_candidates) - len(visible)
    redacted_candidates = [c.model_copy(update={"apply_url": None}) for c in visible]
    return result.model_copy(
        update={
            "ranked_candidates": redacted_candidates,
            "closing_advice": None,
            "improvement_advice": None,
            "data_quality_note": None,
            "locked": True,
            "locked_candidate_count": hidden_count,
        }
    )
