"""add maintenance read write permission keys

Revision ID: 6babe324d7f8
Revises: ce1643bda2e4
Create Date: 2026-10-10 23:32:30.269828

require_permission (app/core/admin_auth.py) does a real DB lookup against
admin_role_permissions on every call -- no hardcoded "role == admin"
bypass. Without this migration, adding these keys to ALL_PERMISSION_KEYS
alone would 403 even the admin role on the Maintenance page's own routes.

Real request, 2026-10: Settings -> Maintenance (embedding-migration run/
cancel/current/server-resources) previously reused universities:read/
write, so there was no way to grant a role Maintenance access
specifically without also granting full university management, or to
revoke it without taking that away too -- same reasoning course_entries:*/
scrape_activity:read's own migrations already give. Grants both keys to
'admin' only; a narrower role gets them later via the Access Control UI,
same as every other permission key here.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "6babe324d7f8"
down_revision: str | None = "ce1643bda2e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'maintenance:read'), ('admin', 'maintenance:write')"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE role_id = 'admin' "
        "AND permission_key IN ('maintenance:read', 'maintenance:write')"
    )
