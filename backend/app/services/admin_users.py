"""Business logic for the admin-panel RBAC system (login, and CRUD for
admin_users / admin_roles / admin_role_permissions). See app.core.admin_auth
for the session/password-hashing primitives this module builds on, and
app.core.auth for the genuinely separate CRM shared-secret gate this does
NOT touch.

ALL_PERMISSION_KEYS is the single source of truth for which permission keys
exist in code today -- the migration that seeded the 'admin' role's initial
rows (87f986ff1b35) has its own independent copy of this same list, which is
normal/expected for a migration (a historical snapshot, not meant to track
future code changes) rather than importing from here.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.admin_auth import hash_password, verify_password

MIN_PASSWORD_LENGTH = 12

ALL_PERMISSION_KEYS = [
    "universities:read",
    "universities:write",
    "alumni:read",
    "alumni:write",
    "records:read",
    "leads:read",
    "leads:review",
    "admin:manage_users",
    "files:write",  # POST /files/upload (app/services/file_storage.py) --
    # generic file storage for the admin panel's own staff, not CRM (that
    # stays on require_shared_secret elsewhere). New key, not reused from
    # universities:write/alumni:write, since this isn't scoped to either
    # resource -- migration 54b86bdbec58 grants it to 'admin'.
]


class EmailAlreadyExistsError(Exception):
    pass


class UserNotFoundError(Exception):
    pass


class RoleNotFoundError(Exception):
    pass


class RoleAlreadyExistsError(Exception):
    pass


class RoleInUseError(Exception):
    """role_id is real and exists, but at least one admin_users row still
    points at it. admin_users.role_id has no ON DELETE clause (implicit
    RESTRICT) -- delete_role() checks this BEFORE issuing the DELETE so the
    caller gets this clear message instead of a raw IntegrityError."""

    _MAX_EMAILS_SHOWN = 10

    def __init__(self, role_id: str, emails: list[str]) -> None:
        shown = ", ".join(emails[: self._MAX_EMAILS_SHOWN])
        if len(emails) > self._MAX_EMAILS_SHOWN:
            shown += f", and {len(emails) - self._MAX_EMAILS_SHOWN} more"
        super().__init__(
            f"role {role_id!r} still has {len(emails)} user(s) assigned ({shown}) -- "
            "reassign them to a different role before deleting this one"
        )
        self.role_id = role_id
        self.emails = emails


class WeakPasswordError(Exception):
    pass


class InvalidPermissionKeyError(Exception):
    pass


@dataclass
class AdminUserRecord:
    user_id: str
    email: str
    role_id: str
    is_active: bool


@dataclass
class AdminRoleRecord:
    role_id: str
    display_name: str
    permission_keys: list[str]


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


# ── users ──────────────────────────────────────────────────────────────

_SELECT_ALL_USERS = text("""
    SELECT user_id, email, role_id, is_active FROM admin_users ORDER BY created_at
""")

_INSERT_USER = text("""
    INSERT INTO admin_users (user_id, email, password_hash, role_id)
    VALUES (:user_id, :email, :password_hash, :role_id)
""")

_SELECT_ROLE_EXISTS = text("SELECT 1 FROM admin_roles WHERE role_id = :role_id")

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


# ── roles + permissions ───────────────────────────────────────────────

_SELECT_ALL_ROLES = text("SELECT role_id, display_name FROM admin_roles ORDER BY created_at")
_SELECT_PERMISSIONS_FOR_ROLE = text(
    "SELECT permission_key FROM admin_role_permissions WHERE role_id = :role_id"
)
_INSERT_ROLE = text(
    "INSERT INTO admin_roles (role_id, display_name) VALUES (:role_id, :display_name)"
)
_DELETE_ROLE_PERMISSIONS = text("DELETE FROM admin_role_permissions WHERE role_id = :role_id")
_INSERT_ROLE_PERMISSION = text(
    "INSERT INTO admin_role_permissions (role_id, permission_key) "
    "VALUES (:role_id, :permission_key)"
)
_SELECT_USER_EMAILS_FOR_ROLE = text(
    "SELECT email FROM admin_users WHERE role_id = :role_id ORDER BY email"
)
_DELETE_ROLE = text("DELETE FROM admin_roles WHERE role_id = :role_id")


async def get_permissions_for_role(engine: AsyncEngine, role_id: str) -> list[str]:
    """The current user's own effective permissions -- used by GET
    /admin-auth/me so the frontend can decide whether to render a route at
    all, not just react to a 403 after the fact. Purely a UX signal: the
    real enforcement is still require_permission on every actual data route."""
    async with engine.connect() as conn:
        rows = (
            (await conn.execute(_SELECT_PERMISSIONS_FOR_ROLE, {"role_id": role_id})).scalars().all()
        )
    return list(rows)


async def list_roles(engine: AsyncEngine) -> list[AdminRoleRecord]:
    async with engine.connect() as conn:
        roles = (await conn.execute(_SELECT_ALL_ROLES)).mappings().all()
        out: list[AdminRoleRecord] = []
        for role in roles:
            perms = (
                (await conn.execute(_SELECT_PERMISSIONS_FOR_ROLE, {"role_id": role["role_id"]}))
                .scalars()
                .all()
            )
            out.append(
                AdminRoleRecord(
                    role_id=role["role_id"],
                    display_name=role["display_name"],
                    permission_keys=sorted(perms),
                )
            )
    return out


async def create_role(engine: AsyncEngine, role_id: str, display_name: str) -> AdminRoleRecord:
    async with engine.begin() as conn:
        existing = (await conn.execute(_SELECT_ROLE_EXISTS, {"role_id": role_id})).first()
        if existing is not None:
            raise RoleAlreadyExistsError(role_id)
        await conn.execute(_INSERT_ROLE, {"role_id": role_id, "display_name": display_name})
    return AdminRoleRecord(role_id=role_id, display_name=display_name, permission_keys=[])


async def delete_role(engine: AsyncEngine, role_id: str) -> None:
    """Real safety check before the actual DELETE, not just a frontend
    guess: admin_role_permissions cascades on delete, but admin_users.role_id
    (schema.sql) has no ON DELETE clause -- an unguarded DELETE while a real
    user still has this role would fail as a raw IntegrityError. This checks
    first and raises RoleInUseError with the real, current list of affected
    emails instead."""
    async with engine.begin() as conn:
        role_exists = (await conn.execute(_SELECT_ROLE_EXISTS, {"role_id": role_id})).first()
        if role_exists is None:
            raise RoleNotFoundError(role_id)
        emails = list(
            (await conn.execute(_SELECT_USER_EMAILS_FOR_ROLE, {"role_id": role_id})).scalars()
        )
        if emails:
            raise RoleInUseError(role_id, emails)
        await conn.execute(_DELETE_ROLE, {"role_id": role_id})


async def set_role_permissions(
    engine: AsyncEngine, role_id: str, permission_keys: list[str]
) -> AdminRoleRecord:
    """Replaces the FULL set of permissions for this role (not additive) --
    matches how the CRUD editor UI presents it: a checkbox list, save
    applies exactly the checked set."""
    unknown = set(permission_keys) - set(ALL_PERMISSION_KEYS)
    if unknown:
        raise InvalidPermissionKeyError(", ".join(sorted(unknown)))
    async with engine.begin() as conn:
        role = (
            (
                await conn.execute(
                    text("SELECT display_name FROM admin_roles WHERE role_id = :role_id"),
                    {"role_id": role_id},
                )
            )
            .mappings()
            .first()
        )
        if role is None:
            raise RoleNotFoundError(role_id)
        await conn.execute(_DELETE_ROLE_PERMISSIONS, {"role_id": role_id})
        for key in permission_keys:
            await conn.execute(_INSERT_ROLE_PERMISSION, {"role_id": role_id, "permission_key": key})
    return AdminRoleRecord(
        role_id=role_id, display_name=role["display_name"], permission_keys=sorted(permission_keys)
    )
