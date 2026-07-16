"""add purge_failed_at column to university_chunks

Revision ID: b9e04f6a3d21
Revises: a4d92e7c5b16
Create Date: 2026-07-16 12:00:00.000000

Delta migration for the purge_failed_at column added to docs/schema.sql.
A non-NULL value is the durable trace that a Purge run selected the row but
its Pinecone delete call failed (vector probably still exists) — the row
stays purgeable and the next Purge retries it, instead of the failure
vanishing with the request (roadmap §9.3).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b9e04f6a3d21"
down_revision: str | None = "a4d92e7c5b16"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_chunks ADD COLUMN purge_failed_at TIMESTAMP")


def downgrade() -> None:
    op.execute("ALTER TABLE university_chunks DROP COLUMN IF EXISTS purge_failed_at")
