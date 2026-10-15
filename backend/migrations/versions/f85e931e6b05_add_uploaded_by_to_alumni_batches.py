"""add uploaded_by to alumni_batches

Revision ID: f85e931e6b05
Revises: d6f72a05d253
Create Date: 2026-10-15 20:52:41.847669

Real request: multiple data-entry staff upload alumni batches, with no way
to tell who uploaded which one -- set only at bulk_upload/bulk_upload_zip
time (the call that creates a NEW batch_id), never touched by a later
add_documents() call on an existing batch, so it always reflects who
STARTED the batch, not who most recently appended to it.

Nullable (every pre-existing batch has no real uploader on record) and
ON DELETE SET NULL (2026-10 precedent: admin_users.delete_user is a real
hard delete already -- a removed staff account must not cascade-delete
the alumni batches they once uploaded, same reasoning admin_action_log's
own ON DELETE CASCADE explicitly does NOT apply here).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f85e931e6b05"
down_revision: str | None = "d6f72a05d253"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE alumni_batches
        ADD COLUMN uploaded_by VARCHAR(50) REFERENCES admin_users(user_id) ON DELETE SET NULL
        """)


def downgrade() -> None:
    op.execute("ALTER TABLE alumni_batches DROP COLUMN uploaded_by")
