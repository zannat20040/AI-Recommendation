"""add last_scrape_error column to university_whitelist_urls

Revision ID: c4d81f2b7e93
Revises: 9b12cd4e6a01
Create Date: 2026-07-14 23:20:00.000000

Delta migration for the last_scrape_error column added to docs/schema.sql.
A non-NULL value marks a whitelisted URL whose last scrape failed after
retries and needs a retry; the next successful scrape clears it. One failing
page no longer fails the whole scrape run.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c4d81f2b7e93"
down_revision: str | None = "9b12cd4e6a01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_whitelist_urls ADD COLUMN last_scrape_error TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE university_whitelist_urls DROP COLUMN IF EXISTS last_scrape_error")
