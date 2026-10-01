"""Admin-panel password-reset token: real, secure, time-limited, single-use.

Redis-backed, same reasoning as app.core.admin_auth's own session tokens and
app.services.otp's OTP codes used to (that module was removed 2026-10 along
with the email-OTP unlock feature it backed -- see app.services.
report_access for its own direct descendant of this exact pattern) -- this
project already leans on Redis for exactly this kind of revocable,
ephemeral state, and a reset token has no reason to be a durable Postgres
row (no schema.sql table exists for it, and none is added here).

Key convention mirrors otp.py's own (historical, now removed): `pwreset:{token_hash}` -> JSON
{"user_id", "email"}, TTL RESET_TOKEN_TTL_SECONDS. Two real differences from
otp.py's OTP codes, both because this is a link a person clicks rather than
a 6-digit code they type:
  - secrets.token_urlsafe(32) (same convention admin_auth.py's own session
    tokens already use), not a short numeric code -- long and unguessable
    enough that there's no separate attempts-budget/lockout needed the way
    otp.py's 6-digit codes require.
  - consume_reset_token uses GETDEL (an atomic get-and-delete in one Redis
    command) rather than otp.py's separate GET-then-DELETE -- a real
    correctness improvement warranted here specifically: this token is a
    full-account-takeover credential if reused, with no attempts-counter
    backstop the way a wrong OTP guess has, so the small race window between
    a plain GET and a later DELETE (two concurrent submits of the same
    link) is worth closing outright rather than accepting.

30-minute TTL (RESET_TOKEN_TTL_SECONDS): longer than the OTP's 10 minutes,
since this flow depends on BOTH an admin noticing/clicking "send reset" AND
the recipient then noticing/clicking the emailed link -- two separate real
people, not one continuous flow -- while still short enough that a stale,
unused link sitting in an inbox is a bounded risk, not an open-ended one.

Fail-CLOSED on a Redis error (same posture as otp.py, the opposite of
rate_limit.py): this gates a real account-takeover-capable action, so
degrading to "treat as invalid" is correct -- the admin can always trigger
another reset once Redis recovers, exactly like a lost/expired token today.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

RESET_TOKEN_TTL_SECONDS = 30 * 60


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _token_key(token: str) -> str:
    return f"pwreset:{_hash_token(token)}"


async def create_reset_token(redis: Redis, user_id: str, email: str) -> str | None:
    """Returns the RAW token (only ever available this once -- only its
    hash is stored) for the caller to build a reset link with, or None on a
    Redis error (fail-closed: no token means no email gets sent with a link
    that could never be validated anyway)."""
    token = secrets.token_urlsafe(32)
    payload = json.dumps({"user_id": user_id, "email": email})
    try:
        await redis.set(_token_key(token), payload, ex=RESET_TOKEN_TTL_SECONDS)
    except RedisError:
        logger.warning(
            "Password-reset token creation failed for user %r (Redis unavailable?)",
            user_id,
            exc_info=True,
        )
        return None
    return token


async def consume_reset_token(redis: Redis, token: str) -> str | None:
    """Atomically fetches and deletes the token in one Redis command
    (GETDEL) -- single-use by construction, not by a separate follow-up
    DELETE call. Returns the user_id on a real, unexpired, not-yet-used
    token; None for every other case (invalid, expired, already used, or a
    Redis error) -- deliberately never distinguished, same "don't leak
    which" reasoning otp.py's own verify_code already documents."""
    try:
        raw = await redis.getdel(_token_key(token))
    except RedisError:
        logger.warning(
            "Password-reset token lookup failed (Redis unavailable?) -- treated as invalid",
            exc_info=True,
        )
        return None
    if raw is None:
        return None
    data = json.loads(raw)
    return data["user_id"]
