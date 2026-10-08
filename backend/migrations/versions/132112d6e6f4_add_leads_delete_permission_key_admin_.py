"""add leads:delete permission key -- admin only

Revision ID: 132112d6e6f4
Revises: c9a4e2f7b315
Create Date: 2026-10-08 18:41:05.209786

require_permission (app/core/admin_auth.py) does a real DB lookup against
admin_role_permissions on every call -- no hardcoded "role == admin"
bypass. Without this migration, adding this key to ALL_PERMISSION_KEYS
alone would 403 even the admin role the moment the new lead-delete route
goes live.

Deliberately separate from leads:review (real request, 2026-10): deleting
a lead -- and everything that cascades from it -- must stay admin-only
even if leads:review is ever granted to a narrower counsellor-only role
later via the Access Control UI -- same reasoning 36ea5bdbdff3's own
docstring already gives for course_entries:delete vs course_entries:write.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "132112d6e6f4"
down_revision: str | None = "c9a4e2f7b315"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'leads:delete')"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE role_id = 'admin' "
        "AND permission_key = 'leads:delete'"
    )
