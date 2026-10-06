"""add scrape activity read permission key

Revision ID: 35a0a061ee7c
Revises: 5124349c4d23
Create Date: 2026-10-06 17:25:27.601582

require_permission (app/core/admin_auth.py) does a real DB lookup against
admin_role_permissions on every call -- adding "scrape_activity:read" to
ALL_PERMISSION_KEYS alone (app/services/admin_roles.py) would 403 even
the admin role without this grant, same reasoning as e9ad27ed7bcb/
fe1a42d9531f.

Real request (2026-10): who can see the new scrape-activity page should be
its own Access Control toggle, not bundled into universities:read. Grants
ONLY 'admin' by default -- extending it to another role is a real
access-control decision left to the Access Control UI.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "35a0a061ee7c"
down_revision: str | None = "5124349c4d23"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'scrape_activity:read')"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE role_id = 'admin' "
        "AND permission_key = 'scrape_activity:read'"
    )
