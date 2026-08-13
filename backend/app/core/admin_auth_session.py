"""Redis-backed admin session mechanism: a cryptographically random opaque
token (secrets.token_urlsafe, same convention otp.py already uses for OTP
codes), stored in Redis as admin_session:{token} -> user_id, TTL
SESSION_TTL_SECONDS. Not JWT: this project already leans on Redis for
exactly this kind of revocable, ephemeral state (OTP, rate limits), and a
JWT's real advantage (stateless verification across independent services)
doesn't apply to a single backend service issuing and checking its own
token. Revoking a session (disable an account, log out everywhere) is one
Redis DEL, not a blocklist scheme.

Fail-CLOSED on a Redis error (same posture as otp.py, the opposite of
rate_limit.py's fail-open): this gates real admin actions on real student
PII, so degrading to "let everyone in" would defeat the point.
"""

import logging
import secrets

from fastapi import HTTPException, status
from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

SESSION_TTL_SECONDS = 24 * 60 * 60  # 24h
SESSION_HEADER = "x-admin-session"


def _session_key(token: str) -> str:
    return f"admin_session:{token}"


def _user_sessions_key(user_id: str) -> str:
    # Secondary index ONLY (2026-08-06, added for password-reset session
    # revocation) -- a Redis SET of this user's live tokens, refreshed on
    # every create_session so its own TTL roughly tracks the newest session.
    # The individual admin_session:{token} keys above remain the real
    # source of truth for whether a session is valid (get_current_admin_user
    # still checks that key directly); a stale token left in this set after
    # its own key already expired just makes revoke_all_sessions's DEL a
    # harmless no-op, never a false grant.
    return f"admin_sessions_by_user:{user_id}"


async def create_session(redis: Redis, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    try:
        await redis.set(_session_key(token), user_id, ex=SESSION_TTL_SECONDS)
        await redis.sadd(_user_sessions_key(user_id), token)
        await redis.expire(_user_sessions_key(user_id), SESSION_TTL_SECONDS)
    except RedisError as exc:
        # Same fail-closed posture as delete_session/_resolve_user_id below --
        # a real, correct 503 beats an unhandled exception turning into a
        # bare-text 500 after however long the socket takes to give up.
        logger.warning("Admin session create failed (Redis unavailable?)", exc_info=True)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "login temporarily unavailable"
        ) from exc
    return token


async def delete_session(redis: Redis, token: str) -> None:
    try:
        user_id = await redis.get(_session_key(token))
        await redis.delete(_session_key(token))
        if user_id is not None:
            uid = user_id.decode() if isinstance(user_id, bytes) else user_id
            await redis.srem(_user_sessions_key(uid), token)
    except RedisError:
        logger.warning("Admin session delete failed (Redis unavailable?)", exc_info=True)


async def revoke_all_sessions(redis: Redis, user_id: str) -> None:
    """Called on a password reset (app.services.password_reset) so a
    session token issued before the reset -- e.g. one held by whoever
    compromised the account in the first place -- doesn't silently survive
    it. Fails silently (logged, not raised): a Redis error here must never
    block the password reset itself from succeeding, same "an optional
    safety step can't take down the real action" posture used elsewhere
    (search_cache.py, email.py)."""
    try:
        key = _user_sessions_key(user_id)
        tokens = await redis.smembers(key)
        if tokens:
            session_keys = [_session_key(t.decode() if isinstance(t, bytes) else t) for t in tokens]
            await redis.delete(*session_keys)
        await redis.delete(key)
    except RedisError:
        logger.warning(
            "Revoke-all-sessions failed for user %r (Redis unavailable?) -- any session "
            "created before this password reset may still be valid until it expires",
            user_id,
            exc_info=True,
        )


async def _resolve_user_id(redis: Redis, token: str) -> str | None:
    try:
        user_id = await redis.get(_session_key(token))
    except RedisError:
        logger.warning(
            "Admin session lookup failed (Redis unavailable?) -- treated as invalid,"
            " stays locked out until Redis recovers",
            exc_info=True,
        )
        return None
    if user_id is None:
        return None
    return user_id.decode() if isinstance(user_id, bytes) else user_id
