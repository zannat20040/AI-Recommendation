"""add course_entries:read/write permission keys -- admin only

Revision ID: e9ad27ed7bcb
Revises: a3d5059fc7cb
Create Date: 2026-08-20 00:00:00.000000

require_permission (app/core/admin_auth.py) does a real DB lookup against
admin_role_permissions on every call -- no hardcoded "role == admin"
bypass (see 87f986ff1b35/54b86bdbec58's own docstrings). Without this
migration, adding these keys to ALL_PERMISSION_KEYS alone would 403 even
the admin role the moment course_entries.py's routes switch from
universities:read/write to course_entries:read/write.

Deliberately grants ONLY 'admin' -- the required baseline so the admin
role isn't locked out of a feature it already used. 'data-team' (which
today separately holds universities:read/write, alumni:read/write,
records:read) is NOT touched here: assigning course_entries:* to it, or
narrowing its existing universities:* grants, is a real access-control
decision left to the Access Control UI, not this migration.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e9ad27ed7bcb"
down_revision: str | None = "a3d5059fc7cb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'course_entries:read'), ('admin', 'course_entries:write')"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE role_id = 'admin' "
        "AND permission_key IN ('course_entries:read', 'course_entries:write')"
    )
