"""add activity read permission key

Revision ID: fe1a42d9531f
Revises: 4f718707f014
Create Date: 2026-09-02 23:05:52.309037

require_permission (app/core/admin_auth.py) does a real DB lookup against
admin_role_permissions on every call -- adding "activity:read" to
ALL_PERMISSION_KEYS alone (app/services/admin_roles.py) would 403 even
the admin role without this grant, same reasoning as e9ad27ed7bcb.

Deliberately grants ONLY 'admin' -- staff activity/presence data is
sensitive, so no other role gets it by default. Extending it to another
role is a real access-control decision left to the Access Control UI.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "fe1a42d9531f"
down_revision: str | None = "4f718707f014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'activity:read')"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE role_id = 'admin' "
        "AND permission_key = 'activity:read'"
    )
