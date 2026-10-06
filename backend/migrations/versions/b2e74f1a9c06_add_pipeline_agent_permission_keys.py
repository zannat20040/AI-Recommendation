"""add pipeline_agent read/write permission keys

Revision ID: b2e74f1a9c06
Revises: f1a9c3d7e825
Create Date: 2026-10-06 00:00:00.000000

require_permission (app/core/admin_auth.py) does a real DB lookup against
admin_role_permissions on every call -- adding these to ALL_PERMISSION_KEYS
alone (app/services/admin_roles.py) would 403 even the admin role without
this grant, same reasoning as e9ad27ed7bcb/fe1a42d9531f/35a0a061ee7c.

Real request (2026-10): who can see the Pipeline Agent page, and separately
who can actually TRIGGER a fully autonomous, zero-human-checkpoint run,
should each be their own Access Control toggle -- not bundled into
universities:read/write, which the agent's own routes were reusing until
now. Grants ONLY 'admin' by default; extending either to another role is a
real access-control decision left to the Access Control UI.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b2e74f1a9c06"
down_revision: str | None = "f1a9c3d7e825"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'pipeline_agent:read'), ('admin', 'pipeline_agent:write')"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE role_id = 'admin' "
        "AND permission_key IN ('pipeline_agent:read', 'pipeline_agent:write')"
    )
