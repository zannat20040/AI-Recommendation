"""remove embedding migration feature: drop embedding_model + maintenance perms

Revision ID: 7c85484d8c9b
Revises: 9c17e9a84bd1
Create Date: 2026-10-16 20:05:00.000000

2026-10 infra simplification: the one-off embedding-migration admin tool
(app/services/embedding_migration.py, the dedicated celery-worker-migration
container, Settings -> Maintenance page) is being removed -- that Pinecone
e5-quota incident was a one-time fix, already run to completion, and the
product owner confirmed the feature won't be needed again (see roadmap).

embedding_model (migration ce1643bda2e4) was written/read ONLY by that one
tool -- no other code path in this project ever sets or reads it (confirmed
by a real grep pass). With the tool gone, it's a column nobody writes
meaningfully (frozen at its DB default forever) and nobody reads -- same
"don't keep a column with no live reader" discipline as migration
9c17e9a84bd1 earlier this same day. Dropping it, not leaving it inert.

maintenance:read/maintenance:write (migration 6babe324d7f8) existed only to
gate that tool's own routes/admin page, both now deleted -- removing the
grant rows. ALL_PERMISSION_KEYS in app/services/admin_roles.py no longer
lists either key (code already updated); this migration cleans up the
admin_role_permissions rows a stale key would otherwise leave behind.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "7c85484d8c9b"
down_revision: str | None = "9c17e9a84bd1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("university_chunks", "alumni_profiles", "approved_recommendations")


def upgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE permission_key IN "
        "('maintenance:read', 'maintenance:write')"
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DROP COLUMN embedding_model")


def downgrade() -> None:
    for table in _TABLES:
        op.execute(
            f"ALTER TABLE {table} ADD COLUMN embedding_model VARCHAR(20) "
            "NOT NULL DEFAULT 'pinecone-e5'"
        )
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'maintenance:read'), ('admin', 'maintenance:write')"
    )
