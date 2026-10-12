"""Business logic for the admin-panel RBAC system's role/permission half
(admin_roles / admin_role_permissions). Split out of app/services/
admin_users.py, which still owns the account half (admin_users) and imports
_SELECT_ROLE_EXISTS back from here -- a role-existence check genuinely
needed by both halves (create_user/update_user validate a user's role_id
with it; delete_role/set_role_permissions here re-check the same thing
before their own writes), conceptually a role concern, so it's defined once,
here, rather than duplicated.

See app.core.admin_auth for the session/password-hashing primitives
admin_users.py builds on, and app.core.auth for the genuinely separate CRM
shared-secret gate neither module touches.

ALL_PERMISSION_KEYS is the single source of truth for which permission keys
exist in code today -- the migration that seeded the 'admin' role's initial
rows (87f986ff1b35) has its own independent copy of this same list, which is
normal/expected for a migration (a historical snapshot, not meant to track
future code changes) rather than importing from here.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

_SELECT_ROLE_EXISTS = text("SELECT 1 FROM admin_roles WHERE role_id = :role_id")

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
    "course_entries:read",  # course_entries.py's own routes + picker --
    "course_entries:write",  # deliberately separate from universities:*
    # so a future narrow data-entry role can manage course PDF data
    # sheets WITHOUT scrape/PDF-upload/delete/purge access. Migration
    # e9ad27ed7bcb grants both to 'admin' only.
    "course_entries:delete",  # 2026-10, real request: delete/bulk-delete
    # must stay admin-only even if course_entries:write is ever granted to
    # a narrower data-entry role later (a real, deliberately separate key
    # from :write, not reused -- same reasoning as leads:read vs
    # leads:review's own split). Migration 36ea5bdbdff3 grants it to
    # 'admin' only.
    "activity:read",  # app/api/routes/activity.py's live/daily/log endpoints
    # (heartbeat itself needs no permission -- any logged-in admin can
    # report their own presence). Migration fe1a42d9531f grants 'admin'
    # only -- staff activity data is sensitive, not a default-on grant.
    "scrape_activity:read",  # GET /universities/{id}/scrape-runs + the
    # admin's "Scrape activity" page (2026-10) -- deliberately separate
    # from universities:read so who can see per-run stage timing/progress
    # is its own Access Control toggle, not bundled into general
    # university-viewing access. Migration 35a0a061ee7c grants 'admin' only.
    "leads:delete",  # 2026-10, real request: hard-delete a lead
    # (student_submissions row) + everything that cascades from it
    # (recommendations, AI responses, candidate reviews, contact,
    # documents, and any approved-recommendation corpus rows, Pinecone
    # vector deleted first -- see admin_actions.delete_student_submission).
    # Deliberately a separate, narrower key from leads:review, not reused --
    # same reasoning as course_entries:delete vs course_entries:write.
    # Migration 132112d6e6f4 grants it to 'admin' only.
    "maintenance:read",  # Settings -> Maintenance page (app/api/routes/
    # embedding_migration.py's GET /current + /server-resources) -- real
    # request, 2026-10: this previously reused universities:read/write, so
    # there was no way to grant someone Maintenance access specifically
    # without also granting full university management, or to revoke it
    # without taking that away too. Deliberately its own key, same
    # reasoning as course_entries:*/scrape_activity:read above. Migration
    # 6babe324d7f8 grants both this and maintenance:write to 'admin' only.
    "maintenance:write",  # POST /embedding-migration/run + /cancel -- the
    # actual trigger/force-stop actions, kept separate from :read so a
    # future role could be granted read-only visibility into a running
    # migration without being able to start or cancel one.
]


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


class InvalidPermissionKeyError(Exception):
    pass


@dataclass
class AdminRoleRecord:
    role_id: str
    display_name: str
    permission_keys: list[str]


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
