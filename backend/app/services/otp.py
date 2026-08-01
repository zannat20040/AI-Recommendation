"""Email OTP gate for the widget's Stage 2 result (Sprint 8/9.x).

Real server-side gate (Option A, 2026-08-01 design decision -- explicitly
NOT a cosmetic CSS-blur: a student inspecting DevTools/network responses
must never see the gated fields before verifying, which a client-side-only
blur cannot guarantee since the full data would already be in the response).

This module owns ONLY the Redis-side gate: the code/attempts/resend
bookkeeping, the verified flag, and a cache of the full MatchResult to
release once verified. It does NOT touch student_submission_ai_responses --
that table's write (persist_ai_response) is scheduled by the /matching/search
route BEFORE this module's redact_for_lock() ever runs, using the real,
un-redacted MatchResult, completely independent of anything in here. See
that route's own comment for the exact ordering guarantee.

Key convention mirrors search_cache.py/scrape_lock.py:
`otp:{submission_id}:code`     -> JSON {"code_hash", "email", "attempts"}, TTL 10 min
`otp:{submission_id}:resend`   -> marker, TTL 60s (resend cooldown)
`otp:{submission_id}:resend_count` -> int, TTL 24h (max 5 resends/day)
`otp:{submission_id}:verified` -> "1", TTL 24h (matches SEARCH_CACHE_TTL_SECONDS --
   once verified, the result stays unlocked for the rest of this "session" window,
   so a retried /matching/search call never re-locks something already proven)
`otp:{submission_id}:result`   -> the full MatchResult JSON, TTL 24h

Fail-CLOSED on a Redis error (locked stays locked), deliberately the
opposite of search_cache.py's fail-open posture: that cache is a pure
performance optimization where degrading to "slower but correct" is the
right trade; this is the actual access-control mechanism, where degrading
to "everyone sees everything" would defeat the one thing this module exists
to guarantee. A Redis outage here means a student's result stays locked
until Redis recovers -- their data is still safely and unconditionally in
Postgres (see the route's own persistence, unaffected either way), never
lost, just not yet revealed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
from dataclasses import dataclass
from enum import Enum

from pydantic import BaseModel, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.services.email import send_otp_email
from app.services.matching import MatchResult

logger = logging.getLogger(__name__)


class VerifyOtpRequest(BaseModel):
    code: str = Field(max_length=6)


class ResendOtpResponse(BaseModel):
    sent: bool
    detail: str


CODE_TTL_SECONDS = 10 * 60
RESEND_COOLDOWN_SECONDS = 60
RESEND_COUNT_TTL_SECONDS = 24 * 60 * 60
MAX_RESENDS_PER_DAY = 5
VERIFIED_TTL_SECONDS = 24 * 60 * 60
RESULT_CACHE_TTL_SECONDS = 24 * 60 * 60
MAX_ATTEMPTS = 5


def _code_key(submission_id: str) -> str:
    return f"otp:{submission_id}:code"


def _resend_marker_key(submission_id: str) -> str:
    return f"otp:{submission_id}:resend"


def _resend_count_key(submission_id: str) -> str:
    return f"otp:{submission_id}:resend_count"


def _verified_key(submission_id: str) -> str:
    return f"otp:{submission_id}:verified"


def _result_key(submission_id: str) -> str:
    return f"otp:{submission_id}:result"


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _generate_code() -> str:
    # secrets.randbelow, not random -- this gates real contact-info
    # collection, not a cosmetic feature; a predictable code would defeat it.
    return f"{secrets.randbelow(1_000_000):06d}"


class SendOutcome(Enum):
    SENT = "sent"
    SKIPPED_ALREADY_ACTIVE = (
        "skipped_already_active"  # idempotent auto-send, see maybe_send_initial_code
    )
    COOLDOWN = "cooldown"
    RESEND_LIMIT_REACHED = "resend_limit_reached"


class VerifyOutcome(Enum):
    OK = "ok"
    WRONG = "wrong"
    EXPIRED = "expired"  # no code on record, OR the final wrong attempt just used it up --
    # deliberately the SAME outcome as a genuinely expired/never-sent code (see this
    # module's own docstring: never leak exactly when the attempt budget ran out)


@dataclass
class VerifyResult:
    outcome: VerifyOutcome
    attempts_remaining: int | None = None  # only set for WRONG, and only once >= 2 wrong so far


async def _send_code(
    redis: Redis,
    settings: Settings,
    submission_id: str,
    email: str,
    *,
    force: bool,
    bypass_cooldown: bool = False,
) -> SendOutcome:
    try:
        if not force and await redis.exists(_code_key(submission_id)):
            return SendOutcome.SKIPPED_ALREADY_ACTIVE
        if force:
            # bypass_cooldown (email-change only, see resend_code_for_new_email):
            # the 60s cooldown exists to stop rapid-fire Resend-button clicks
            # against the SAME address, which doesn't apply when the address
            # itself just changed -- the daily resend_count cap still applies
            # either way, so repeatedly changing email can't bypass that budget.
            if not bypass_cooldown and await redis.exists(_resend_marker_key(submission_id)):
                return SendOutcome.COOLDOWN
            resend_count = int(await redis.get(_resend_count_key(submission_id)) or 0)
            if resend_count >= MAX_RESENDS_PER_DAY:
                return SendOutcome.RESEND_LIMIT_REACHED

        code = _generate_code()
        payload = json.dumps({"code_hash": _hash_code(code), "email": email, "attempts": 0})
        await redis.set(_code_key(submission_id), payload, ex=CODE_TTL_SECONDS)
        await redis.set(_resend_marker_key(submission_id), "1", ex=RESEND_COOLDOWN_SECONDS)
        await redis.incr(_resend_count_key(submission_id))
        await redis.expire(_resend_count_key(submission_id), RESEND_COUNT_TTL_SECONDS)
    except RedisError:
        logger.warning(
            "OTP send failed for submission %r (Redis unavailable?) -- "
            "student stays locked until Redis recovers",
            submission_id,
            exc_info=True,
        )
        return SendOutcome.COOLDOWN  # fail-closed: don't report SENT if we can't be sure

    await send_otp_email(settings, email, code, expiry_minutes=CODE_TTL_SECONDS // 60)
    return SendOutcome.SENT


async def maybe_send_initial_code(
    redis: Redis, settings: Settings, submission_id: str, email: str
) -> SendOutcome:
    """Called unconditionally (fire-and-forget background task) every time
    /matching/search locks a result -- idempotent by design (force=False):
    a retried search or a page reload for an already-pending code is a
    no-op, not a fresh email. The explicit Resend button is the only path
    that passes force=True."""
    return await _send_code(redis, settings, submission_id, email, force=False)


async def resend_code(
    redis: Redis, settings: Settings, submission_id: str, email: str
) -> SendOutcome:
    return await _send_code(redis, settings, submission_id, email, force=True)


async def resend_code_for_new_email(
    redis: Redis, settings: Settings, submission_id: str, email: str
) -> SendOutcome:
    """Email-change only -- bypasses the 60s cooldown (see _send_code's own
    comment) since a just-changed address was never sent a code to be
    "waiting" against; the daily resend_count limit is NOT bypassed, so
    repeatedly changing email can't be used to route around that budget."""
    return await _send_code(redis, settings, submission_id, email, force=True, bypass_cooldown=True)


async def invalidate_code(redis: Redis, submission_id: str) -> None:
    """Called when the student changes their contact email mid-flow -- a
    code already sent to the OLD address must never verify the new one."""
    try:
        await redis.delete(_code_key(submission_id))
    except RedisError:
        logger.warning(
            "OTP invalidation failed for submission %r (Redis unavailable?)",
            submission_id,
            exc_info=True,
        )


async def verify_code(redis: Redis, submission_id: str, code: str) -> VerifyResult:
    try:
        raw = await redis.get(_code_key(submission_id))
    except RedisError:
        logger.warning(
            "OTP verify failed for submission %r (Redis unavailable?) -- treated as expired",
            submission_id,
            exc_info=True,
        )
        return VerifyResult(VerifyOutcome.EXPIRED)
    if raw is None:
        return VerifyResult(VerifyOutcome.EXPIRED)

    data = json.loads(raw)
    if _hash_code(code) == data["code_hash"]:
        try:
            await redis.delete(_code_key(submission_id))  # single-use
            await redis.set(_verified_key(submission_id), "1", ex=VERIFIED_TTL_SECONDS)
        except RedisError:
            logger.warning(
                "OTP mark-verified failed for submission %r (Redis unavailable?)",
                submission_id,
                exc_info=True,
            )
            return VerifyResult(VerifyOutcome.EXPIRED)
        return VerifyResult(VerifyOutcome.OK)

    attempts = data["attempts"] + 1
    if attempts >= MAX_ATTEMPTS:
        # crosses the budget on THIS attempt -- invalidated outright, reported
        # identically to a plain expired code (see VerifyOutcome.EXPIRED's own
        # docstring: never a distinct "you're locked out" message)
        try:
            await redis.delete(_code_key(submission_id))
        except RedisError:
            pass
        return VerifyResult(VerifyOutcome.EXPIRED)

    try:
        data["attempts"] = attempts
        await redis.set(_code_key(submission_id), json.dumps(data), keepttl=True)
    except RedisError:
        logger.warning(
            "OTP attempt-count update failed for submission %r (Redis unavailable?)",
            submission_id,
            exc_info=True,
        )
    remaining = MAX_ATTEMPTS - attempts
    # Only surface the exact remaining budget once 2+ attempts have failed --
    # never on the first miss, so a bad-faith actor isn't handed the full
    # budget up front (this module's own docstring / the approved design).
    return VerifyResult(
        VerifyOutcome.WRONG, attempts_remaining=remaining if attempts >= 2 else None
    )


async def is_verified(redis: Redis, submission_id: str) -> bool:
    """Fail-CLOSED (see module docstring) -- a Redis error here returns
    False (still locked), the opposite of search_cache.py's own get()."""
    try:
        return bool(await redis.exists(_verified_key(submission_id)))
    except RedisError:
        logger.warning(
            "OTP verified-check failed for submission %r (Redis unavailable?) -- "
            "stays locked until Redis recovers",
            submission_id,
            exc_info=True,
        )
        return False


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
