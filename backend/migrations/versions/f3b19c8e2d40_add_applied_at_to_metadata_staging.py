"""add applied_at column to university_metadata_staging

Revision ID: f3b19c8e2d40
Revises: e8a26d4f1c07
Create Date: 2026-07-15 14:00:00.000000

Delta migration for the applied_at column added to docs/schema.sql.
A non-NULL value marks a staged metadata delta that went live via cutover —
stamped in the same Postgres transaction as the chunk status flip, so chunks
and metadata can never disagree about whether a cutover happened.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f3b19c8e2d40"
down_revision: str | None = "e8a26d4f1c07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_metadata_staging ADD COLUMN applied_at TIMESTAMP")


def downgrade() -> None:
    op.execute("ALTER TABLE university_metadata_staging DROP COLUMN IF EXISTS applied_at")
