"""add superseded_at column to university_chunks

Revision ID: a4d92e7c5b16
Revises: f3b19c8e2d40
Create Date: 2026-07-15 15:30:00.000000

Delta migration for the superseded_at column added to docs/schema.sql.
A new scrape marks the previous scrape's still-staging chunks superseded (in
the same transaction that inserts the replacement batch), so multiple scrapes
before a cutover no longer produce duplicate promotions: cutover only ever
promotes staging chunks with superseded_at IS NULL. The chunk status
vocabulary (staging | scraped | flagged) is unchanged.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a4d92e7c5b16"
down_revision: str | None = "f3b19c8e2d40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_chunks ADD COLUMN superseded_at TIMESTAMP")


def downgrade() -> None:
    op.execute("ALTER TABLE university_chunks DROP COLUMN IF EXISTS superseded_at")
