"""Business logic for the admin-panel RBAC system's account half (login,
admin_users CRUD). See app.services.admin_roles for the role/permission half
(admin_roles/admin_role_permissions) this module imports _SELECT_ROLE_EXISTS
from -- create_user/update_user validate a user's role_id with it. See
app.core.admin_auth for the session/password-hashing primitives this module
builds on, and app.core.auth for the genuinely separate CRM shared-secret
gate this does NOT touch.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.admin_auth import hash_password, verify_password
from app.services.admin_roles import _SELECT_ROLE_EXISTS, RoleNotFoundError

MIN_PASSWORD_LENGTH = 12


class EmailAlreadyExistsError(Exception):
    pass


class UserNotFoundError(Exception):
    pass


class WeakPasswordError(Exception):
    pass


@dataclass
class AdminUserRecord:
    user_id: str
    email: str
    role_id: str
    is_active: bool


def _check_password_strength(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")


# ── login ──────────────────────────────────────────────────────────────

_SELECT_USER_BY_EMAIL = text("""
    SELECT user_id, email, password_hash, role_id, is_active
    FROM admin_users WHERE email = :email
""")

_UPDATE_LAST_LOGIN = text("""
    UPDATE admin_users SET last_login_at = CURRENT_TIMESTAMP WHERE user_id = :user_id
""")


async def verify_login(engine: AsyncEngine, email: str, password: str) -> AdminUserRecord | None:
    """Returns None for ANY failure reason (unknown email, wrong password,
    disabled account) -- never distinguished, so a caller can't use the
    response to enumerate valid admin emails."""
    async with engine.begin() as conn:
        result = await conn.execute(_SELECT_USER_BY_EMAIL, {"email": email})
        row = result.mappings().first()
        if row is None or not row["is_active"]:
            return None
        if not verify_password(password, row["password_hash"]):
            return None
        await conn.execute(_UPDATE_LAST_LOGIN, {"user_id": row["user_id"]})
    return AdminUserRecord(
        user_id=row["user_id"],
        email=row["email"],
        role_id=row["role_id"],
        is_active=row["is_active"],
    )


async def get_user_by_email(engine: AsyncEngine, email: str) -> AdminUserRecord | None:
    """Self-service forgot-password lookup (app.api.routes.admin_auth's
    /forgot-password) -- same is_active gate as verify_login, no password
    involved. The route calling this must still return an identical
    response regardless of whether this returns a user or None, same
    enumeration-prevention reasoning verify_login's own docstring states."""
    async with engine.begin() as conn:
        result = await conn.execute(_SELECT_USER_BY_EMAIL, {"email": email})
        row = result.mappings().first()
    if row is None or not row["is_active"]:
        return None
    return AdminUserRecord(
        user_id=row["user_id"],
        email=row["email"],
        role_id=row["role_id"],
        is_active=row["is_active"],
    )


# ── users ──────────────────────────────────────────────────────────────

_SELECT_ALL_USERS = text("""
    SELECT user_id, email, role_id, is_active FROM admin_users ORDER BY created_at
""")

_INSERT_USER = text("""
    INSERT INTO admin_users (user_id, email, password_hash, role_id)
    VALUES (:user_id, :email, :password_hash, :role_id)
""")

_UPDATE_USER = text("""
    UPDATE admin_users SET role_id = :role_id, is_active = :is_active WHERE user_id = :user_id
""")


async def list_users(engine: AsyncEngine) -> list[AdminUserRecord]:
    async with engine.connect() as conn:
        result = await conn.execute(_SELECT_ALL_USERS)
        rows = result.mappings().all()
    return [
        AdminUserRecord(
            user_id=r["user_id"], email=r["email"], role_id=r["role_id"], is_active=r["is_active"]
        )
        for r in rows
    ]


@dataclass
class AdminUserPage:
    items: list[AdminUserRecord]
    total: int  # accounts matching role tab + search (the pager's total)
    page: int
    page_size: int
    counts_by_role: dict[str, int]  # tab badges: search-independent
    active: int  # whole-table figures for the footer, filter-independent
    suspended: int


_COUNT_USERS_BY_ROLE = text("""
    SELECT role_id, COUNT(*) AS n FROM admin_users GROUP BY role_id
""")

_COUNT_USERS_BY_ACTIVE = text("""
    SELECT COUNT(*) FILTER (WHERE is_active) AS active,
           COUNT(*) FILTER (WHERE NOT is_active) AS suspended
    FROM admin_users
""")

# Same match as the old in-browser filter: email or user_id, case-insensitive
# substring. `%`/`_` in the user's text are escaped so they match literally.
_USERS_PAGE_WHERE = """
    WHERE (CAST(:role AS TEXT) IS NULL OR role_id = CAST(:role AS TEXT))
      AND (CAST(:pattern AS TEXT) IS NULL
           OR email ILIKE CAST(:pattern AS TEXT) ESCAPE '\\'
           OR user_id ILIKE CAST(:pattern AS TEXT) ESCAPE '\\')
"""

_SELECT_USERS_PAGE = text(
    "SELECT user_id, email, role_id, is_active FROM admin_users"
    + _USERS_PAGE_WHERE
    + " ORDER BY created_at, user_id LIMIT :limit OFFSET :offset"
)

_COUNT_USERS_PAGE = text("SELECT COUNT(*) FROM admin_users" + _USERS_PAGE_WHERE)


async def list_users_page(
    engine: AsyncEngine,
    *,
    page: int,
    page_size: int,
    role: str | None = None,
    search: str = "",
) -> AdminUserPage:
    term = search.strip()
    pattern = (
        "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        if term
        else None
    )
    params = {"role": role, "pattern": pattern}
    async with engine.connect() as conn:
        total = (await conn.execute(_COUNT_USERS_PAGE, params)).scalar_one()
        rows = (
            (
                await conn.execute(
                    _SELECT_USERS_PAGE,
                    {**params, "limit": page_size, "offset": (page - 1) * page_size},
                )
            )
            .mappings()
            .all()
        )
        by_role = {
            r["role_id"]: r["n"] for r in (await conn.execute(_COUNT_USERS_BY_ROLE)).mappings()
        }
        flags = (await conn.execute(_COUNT_USERS_BY_ACTIVE)).one()
    return AdminUserPage(
        items=[
            AdminUserRecord(
                user_id=r["user_id"],
                email=r["email"],
                role_id=r["role_id"],
                is_active=r["is_active"],
            )
            for r in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
        counts_by_role=by_role,
        active=flags.active,
        suspended=flags.suspended,
    )


async def create_user(
    engine: AsyncEngine, email: str, password: str, role_id: str
) -> AdminUserRecord:
    _check_password_strength(password)
    user_id = f"usr-{uuid4().hex[:12]}"
    password_hash = hash_password(password)
    async with engine.begin() as conn:
        role_exists = (await conn.execute(_SELECT_ROLE_EXISTS, {"role_id": role_id})).first()
        if role_exists is None:
            raise RoleNotFoundError(role_id)
        existing = (await conn.execute(_SELECT_USER_BY_EMAIL, {"email": email})).first()
        if existing is not None:
            raise EmailAlreadyExistsError(email)
        await conn.execute(
            _INSERT_USER,
            {
                "user_id": user_id,
                "email": email,
                "password_hash": password_hash,
                "role_id": role_id,
            },
        )
    return AdminUserRecord(user_id=user_id, email=email, role_id=role_id, is_active=True)


_SELECT_USER_BY_ID = text(
    "SELECT user_id, email, role_id, is_active FROM admin_users WHERE user_id = :user_id"
)


async def update_user(
    engine: AsyncEngine, user_id: str, *, role_id: str, is_active: bool
) -> AdminUserRecord:
    async with engine.begin() as conn:
        role_exists = (await conn.execute(_SELECT_ROLE_EXISTS, {"role_id": role_id})).first()
        if role_exists is None:
            raise RoleNotFoundError(role_id)
        result = await conn.execute(
            _UPDATE_USER, {"user_id": user_id, "role_id": role_id, "is_active": is_active}
        )
        if result.rowcount == 0:
            raise UserNotFoundError(user_id)
        row = (await conn.execute(_SELECT_USER_BY_ID, {"user_id": user_id})).mappings().first()
    return AdminUserRecord(
        user_id=row["user_id"],
        email=row["email"],
        role_id=row["role_id"],
        is_active=row["is_active"],
    )


_DELETE_USER = text("DELETE FROM admin_users WHERE user_id = :user_id")


async def delete_user(engine: AsyncEngine, user_id: str) -> None:
    """Real hard delete -- admin_action_log/admin_daily_activity both cascade
    on this FK (docs/schema.sql), so this also clears that user's own
    activity/audit history, not just the account row. Self-delete (deleting
    the account you're currently logged in as) is rejected one layer up, in
    the route, where the acting user's own identity is available."""
    async with engine.begin() as conn:
        result = await conn.execute(_DELETE_USER, {"user_id": user_id})
    if result.rowcount == 0:
        raise UserNotFoundError(user_id)


async def get_user(engine: AsyncEngine, user_id: str) -> AdminUserRecord | None:
    """The one lookup missing before password reset needed it: the admin-
    triggered "send reset" endpoint (app.api.routes.admin_management) needs
    this user's real email to send to, before app.services.password_reset
    has anything to do with it."""
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_USER_BY_ID, {"user_id": user_id})).mappings().first()
    if row is None:
        return None
    return AdminUserRecord(
        user_id=row["user_id"],
        email=row["email"],
        role_id=row["role_id"],
        is_active=row["is_active"],
    )


_UPDATE_PASSWORD_HASH = text(
    "UPDATE admin_users SET password_hash = :password_hash WHERE user_id = :user_id"
)


async def set_password(engine: AsyncEngine, user_id: str, new_password: str) -> None:
    """Consumed by the public /admin-auth/reset-password route, AFTER
    app.services.password_reset.consume_reset_token has already proven the
    token was real, unexpired, and unused. Reuses hash_password (Argon2id)
    from app.core.admin_auth and the SAME _check_password_strength gate
    create_user already applies -- no new hashing or strength logic."""
    _check_password_strength(new_password)
    password_hash = hash_password(new_password)
    async with engine.begin() as conn:
        result = await conn.execute(
            _UPDATE_PASSWORD_HASH, {"user_id": user_id, "password_hash": password_hash}
        )
    if result.rowcount == 0:
        raise UserNotFoundError(user_id)
