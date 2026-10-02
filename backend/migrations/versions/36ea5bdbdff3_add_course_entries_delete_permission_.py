"""add course_entries:delete permission key -- admin only

Revision ID: 36ea5bdbdff3
Revises: dceef5764d14
Create Date: 2026-10-03 00:00:00.000000

require_permission (app/core/admin_auth.py) does a real DB lookup against
admin_role_permissions on every call -- no hardcoded "role == admin"
bypass. Without this migration, adding this key to ALL_PERMISSION_KEYS
alone would 403 even the admin role the moment the course entry delete
route switches from course_entries:write to this new, narrower key.

Deliberately separate from course_entries:write (real request, 2026-10):
delete/bulk-delete must stay admin-only even if course_entries:write is
ever granted to a narrower data-entry role later via the Access Control
UI -- same reasoning e9ad27ed7bcb's own docstring already gives for why
course_entries:* exists separately from universities:*, one level more
granular.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "36ea5bdbdff3"
down_revision: str | None = "dceef5764d14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'course_entries:delete')"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE role_id = 'admin' "
        "AND permission_key = 'course_entries:delete'"
    )
