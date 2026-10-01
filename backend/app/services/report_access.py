"""Full-report download token: real, secure, time-limited, multi-use.

Direct copy of password_reset.py's Redis-token pattern (same
hashlib.sha256 + secrets.token_urlsafe(32) + TTL'd key convention,
same fail-closed posture on a Redis error) -- this codebase's own
established convention for an unguessable link a person clicks, not a
short code they type. One deliberate difference from password_reset.py:
resolve_report_token uses a plain GET, not GETDEL -- a report link is
expected to be opened/re-opened multiple times (a student re-downloading
their PDF later, or opening it on a different device), unlike a
password-reset token, which is a one-time, full-account-takeover
credential that must never survive a second use.

REPORT_TOKEN_TTL_SECONDS (a week) is long enough that a student who
doesn't open the email right away still has a real chance to, while
still bounding how long a stale link sits valid.
"""

from __future__ import annotations

import hashlib
import logging
import secrets

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

REPORT_TOKEN_TTL_SECONDS = 7 * 24 * 60 * 60


def _token_key(token: str) -> str:
    return f"report:{hashlib.sha256(token.encode()).hexdigest()}"


async def create_report_token(redis: Redis, submission_id: str) -> str | None:
    """Returns the RAW token (only its hash is stored) for the caller to
    build a report link with, or None on a Redis error (fail-closed: no
    token means no email gets sent with a link that could never resolve
    anyway)."""
    token = secrets.token_urlsafe(32)
    try:
        await redis.set(_token_key(token), submission_id, ex=REPORT_TOKEN_TTL_SECONDS)
    except RedisError:
        logger.warning(
            "report token creation failed for submission %r (Redis unavailable?)",
            submission_id,
            exc_info=True,
        )
        return None
    return token


async def resolve_report_token(redis: Redis, token: str) -> str | None:
    """Returns the submission_id for a real, unexpired token; None for
    every other case (invalid, expired, or a Redis error) -- deliberately
    never distinguished, same "don't leak which" reasoning otp.py's own
    verify_code used to document. GET, not GETDEL -- see this module's own
    docstring for why a report link must survive being opened more than
    once."""
    try:
        raw = await redis.get(_token_key(token))
    except RedisError:
        logger.warning(
            "report token lookup failed (Redis unavailable?) -- treated as invalid", exc_info=True
        )
        return None
    if raw is None:
        return None
    return raw.decode() if isinstance(raw, bytes) else raw
