"""add error column to university_metadata_staging

Revision ID: 9b12cd4e6a01
Revises: 7c41e9a0b3d5
Create Date: 2026-07-14 22:30:00.000000

Delta migration for the error column added to docs/schema.sql. A non-NULL
error records a delta-check run that failed after retries (e.g. LLM rate
limit) so it is never silently lost; proposed_changes is {} on those rows.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "9b12cd4e6a01"
down_revision: str | None = "7c41e9a0b3d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_metadata_staging ADD COLUMN error TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE university_metadata_staging DROP COLUMN IF EXISTS error")
