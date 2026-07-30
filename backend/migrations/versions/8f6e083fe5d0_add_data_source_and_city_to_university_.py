"""add data_source and city to university_metadata

Revision ID: 8f6e083fe5d0
Revises: 9efc642a4767
Create Date: 2026-07-29 23:08:10.468565

Two additive columns for the Excel bootstrap-import pipeline (275-university
HSEDU rollup, docs/roadmap.md), both nullable/defaulted so nothing existing
breaks:

- data_source VARCHAR(20) DEFAULT 'scraped' -- lets a future real scrape
  detect-and-replace an Excel-imported row instead of creating a duplicate.
  Every existing row is real-scraped/manually-created data, hence the
  default; only the new import pipeline ever writes 'excel_import'.
- city VARCHAR(100) -- mirrors country's own addition (migration
  6acc0531755d): nullable, not backfilled here, existing rows stay NULL.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "8f6e083fe5d0"
down_revision: str | None = "9efc642a4767"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE university_metadata ADD COLUMN data_source VARCHAR(20) DEFAULT 'scraped'"
    )
    op.execute("ALTER TABLE university_metadata ADD COLUMN city VARCHAR(100)")


def downgrade() -> None:
    op.execute("ALTER TABLE university_metadata DROP COLUMN IF EXISTS city")
    op.execute("ALTER TABLE university_metadata DROP COLUMN IF EXISTS data_source")
