"""Per-user auth for the admin panel -- session-based, Redis-backed, Argon2
password hashing. Genuinely separate from app.core.auth.require_shared_secret
(CRM's own gate, untouched -- see that module's docstring). This replaces
require_shared_secret ONLY on the admin panel's own routes (universities.py,
alumni.py, pdfs.py, admin_submissions_router); crm_router/submissions_router
stay on the shared secret exclusively.

Session mechanism: a cryptographically random opaque token (secrets.token_urlsafe,
same convention otp.py already uses for OTP codes), stored in Redis as
admin_session:{token} -> user_id, TTL SESSION_TTL_SECONDS. Not JWT: this
project already leans on Redis for exactly this kind of revocable, ephemeral
state (OTP, rate limits), and a JWT's real advantage (stateless verification
across independent services) doesn't apply to a single backend service
issuing and checking its own token. Revoking a session (disable an account,
log out everywhere) is one Redis DEL, not a blocklist scheme.

Password hashing: Argon2id (argon2-cffi) -- OWASP's current first
recommendation, memory-hard, a real fixed library, never home-rolled.

Fail-CLOSED on a Redis error (same posture as otp.py, the opposite of
rate_limit.py's fail-open): this gates real admin actions on real student
PII, so degrading to "let everyone in" would defeat the point.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

SESSION_TTL_SECONDS = 24 * 60 * 60  # 24h
SESSION_HEADER = "x-admin-session"

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False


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


@dataclass
class AdminUser:
    user_id: str
    email: str
    role_id: str
    is_active: bool


_SELECT_USER_BY_ID = text("""
    SELECT user_id, email, role_id, is_active FROM admin_users WHERE user_id = :user_id
""")


async def _load_user(engine: AsyncEngine, user_id: str) -> AdminUser | None:
    async with engine.connect() as conn:
        result = await conn.execute(_SELECT_USER_BY_ID, {"user_id": user_id})
        row = result.mappings().first()
    if row is None:
        return None
    return AdminUser(
        user_id=row["user_id"],
        email=row["email"],
        role_id=row["role_id"],
        is_active=row["is_active"],
    )


async def get_current_admin_user(request: Request) -> AdminUser:
    """The real "is this user logged in" gate. A blank/missing session
    header, an expired/unknown token, or an account since disabled/deleted
    all collapse to the same 401 -- never distinguished in the response, so
    a caller can't use this to probe which case applies."""
    token = request.headers.get(SESSION_HEADER)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not logged in")
    clients = request.app.state.clients
    user_id = await _resolve_user_id(clients.redis, token)
    if user_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "session expired or invalid")
    user = await _load_user(clients.engine, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "session expired or invalid")
    return user


_SELECT_ROLE_HAS_PERMISSION = text("""
    SELECT 1 FROM admin_role_permissions
    WHERE role_id = :role_id AND permission_key = :permission_key
""")


def require_permission(permission_key: str):
    """Dependency factory -- same shape as app.services.rate_limit.rate_limiter
    and app.core.auth.require_shared_secret's own Depends() pattern:
    `Depends(require_permission("universities:write"))`. Real, deterministic
    DB lookup every call -- never a cached/trusted claim from anywhere else,
    same "the backend is the one source of truth" posture as every other
    Depends()-based gate in this codebase."""

    async def _dependency(
        request: Request, user: AdminUser = Depends(get_current_admin_user)
    ) -> AdminUser:
        engine = request.app.state.clients.engine
        async with engine.connect() as conn:
            result = await conn.execute(
                _SELECT_ROLE_HAS_PERMISSION,
                {"role_id": user.role_id, "permission_key": permission_key},
            )
            if result.first() is None:
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    f"your role does not have the '{permission_key}' permission",
                )
        return user

    return _dependency
