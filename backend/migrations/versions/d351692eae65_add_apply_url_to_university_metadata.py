"""add apply_url to university metadata

Revision ID: d351692eae65
Revises: 8f6e083fe5d0
Create Date: 2026-07-30 22:22:33.237719

Nullable — no existing university has this set. Staff fill it in per
university via the admin requirements card; the matching engine surfaces
it as an "Apply now" link on a ranked candidate when present.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d351692eae65"
down_revision: str | None = "8f6e083fe5d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_metadata ADD COLUMN apply_url TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE university_metadata DROP COLUMN IF EXISTS apply_url")
