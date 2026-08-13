"""add files:write permission key -- POST /files/upload's real gate

Revision ID: 54b86bdbec58
Revises: b3d9f27a5e61
Create Date: 2026-08-06 16:51:15.309392

require_permission (app/core/admin_auth.py) does a real DB lookup against
admin_role_permissions on every call -- it has no hardcoded "role == admin"
bypass (see 87f986ff1b35's own docstring: "not a hardcoded role check").
That means adding a new key to ALL_PERMISSION_KEYS (app/services/
admin_users.py) alone does NOT grant it to anyone, including 'admin' --
without this migration, POST /files/upload would 403 even the admin role
until someone manually re-grants it via the Access Control UI. This grants
it to 'admin' the same way 87f986ff1b35 originally seeded that role's
initial 8 keys, so "Administrator always keeps every permission" stays true
in practice, not just in the UI's own copy for it.

POST /files/upload was originally gated on require_shared_secret (CRM's
static secret), then switched to real per-user RBAC once the actual caller
was confirmed to be admin-panel staff uploading their own files, not an
external CRM system -- this migration is that correction, not a new
feature.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "54b86bdbec58"
down_revision: str | None = "b3d9f27a5e61"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'files:write')"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE role_id = 'admin' AND permission_key = 'files:write'"
    )
