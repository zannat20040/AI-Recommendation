"""add university_metadata.official_website

Revision ID: d4b7f2a91c58
Revises: c3a5e70d19b4
Create Date: 2026-12-05 22:00:00.000000

ADDITIVE. The university's root website, used ONLY as the starting point for
course-page discovery. It is deliberately not a whitelist row: whitelist links
are scraped, and a root domain must never be scraped.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d4b7f2a91c58"
down_revision: str | None = "c3a5e70d19b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_metadata ADD COLUMN official_website TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE university_metadata DROP COLUMN IF EXISTS official_website")
