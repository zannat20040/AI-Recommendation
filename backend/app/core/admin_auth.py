"""Per-user auth for the admin panel -- session-based, Redis-backed, Argon2
password hashing. Genuinely separate from app.core.auth.require_shared_secret
(CRM's own gate, untouched -- see that module's docstring). This replaces
require_shared_secret ONLY on the admin panel's own routes (universities.py,
alumni.py, pdfs.py, admin_submissions_router); crm_router/submissions_router
stay on the shared secret exclusively.

Password hashing lives in admin_auth_hashing.py; the Redis-backed session
mechanism (create/delete/revoke a session, the opaque token scheme) lives in
admin_auth_session.py. This module re-exports both -- every existing
`from app.core.admin_auth import hash_password/create_session/...` import
keeps resolving unchanged -- and keeps the RBAC surface: AdminUser,
get_current_admin_user, require_permission, which tie a session back to a
real, current admin_users/admin_role_permissions row.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.admin_auth_hashing import hash_password, verify_password
from app.core.admin_auth_session import (
    SESSION_HEADER,
    SESSION_TTL_SECONDS,
    _resolve_user_id,
    create_session,
    delete_session,
    revoke_all_sessions,
)

__all__ = [
    "hash_password",
    "verify_password",
    "SESSION_HEADER",
    "SESSION_TTL_SECONDS",
    "create_session",
    "delete_session",
    "revoke_all_sessions",
    "AdminUser",
    "get_current_admin_user",
    "require_permission",
]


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
