"""add nationality and current_residence_country to student_submissions

Revision ID: e2b9a71f4c86
Revises: b7d4f19a6c53
Create Date: 2026-07-28 21:00:00.000000

Part 2 of un-deferring widget collection of these two fields (Part 1 is the
alumni pipeline's own alumni_nationality/alumni_current_residence_country,
migration c1a7d94f0b52) -- see docs/roadmap.md 9.8. Same two independent,
geography-related facts, same VARCHAR(100) width, both nullable (a document
that doesn't state either, or a failed extraction, leaves it unknown rather
than fabricated -- matching every other document-derived column on this
table). Note: this makes the DATA collectible/storable only -- whether
Sprint 7's hard filter should actually weigh these fields is a separate,
still-open design question this migration does not decide.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e2b9a71f4c86"
down_revision: str | None = "b7d4f19a6c53"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE student_submissions ADD COLUMN nationality VARCHAR(100)")
    op.execute("ALTER TABLE student_submissions ADD COLUMN current_residence_country VARCHAR(100)")


def downgrade() -> None:
    op.execute("ALTER TABLE student_submissions DROP COLUMN IF EXISTS current_residence_country")
    op.execute("ALTER TABLE student_submissions DROP COLUMN IF EXISTS nationality")
