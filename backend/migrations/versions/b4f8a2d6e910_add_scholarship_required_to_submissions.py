"""add scholarship_required to student_submissions

Revision ID: b4f8a2d6e910
Revises: d351692eae65
Create Date: 2026-07-31 14:00:00.000000

Student-facing "would you need a scholarship" preference field (widget chat
flow + document-upload review form) -- distinct from alumni_got_scholarship
(an alumni's real OUTCOME, whether one was actually awarded, already on
alumni_profiles). This is a live student's stated NEED before any outcome
exists, and has no alumni-side equivalent by design (out of scope, see
docs/roadmap.md). Nullable BOOLEAN, same convention as every other
document-derived/manual column on this table: NULL means "not stated,"
never a fabricated default. Matching engine uses this only as a context-only
mention alongside university_metadata.scholarship_available (already
existed, previously completely unwired) -- deliberately NOT a new hard-
filter dimension.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b4f8a2d6e910"
down_revision: str | None = "d351692eae65"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE student_submissions ADD COLUMN scholarship_required BOOLEAN")


def downgrade() -> None:
    op.execute("ALTER TABLE student_submissions DROP COLUMN IF EXISTS scholarship_required")
