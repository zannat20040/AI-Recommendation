"""add previous_education_fully_english/moi_accepted to student_submissions

Revision ID: 01d0cb63ba90
Revises: 82ad01ffa45c
Create Date: 2026-07-19 18:30:00.000000

Phase 1 shipped without these two columns: Pass 2/3 extraction (reused
as-is from the alumni pipeline) has always populated
alumni_english_requirement_waived/alumni_moi_accepted when a document
states them, but nothing downstream read or stored that signal past a
throwaway draft classification -- the review screen's finalize step
(review_submission()) hardcoded both to False regardless of what was
extracted. This migration adds storage so the review screen can surface
the extracted value (as an editable checkbox, matching the chat flow's
existing questions) and the student's final answer can actually persist.

Both nullable: existing rows (and any submission where no document stated
either fact) leave them unknown rather than fabricated -- same rationale
as every other document-derived column on this table.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "01d0cb63ba90"
down_revision: str | None = "82ad01ffa45c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE student_submissions
        ADD COLUMN previous_education_fully_english BOOLEAN,
        ADD COLUMN moi_accepted BOOLEAN
        """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE student_submissions
        DROP COLUMN IF EXISTS previous_education_fully_english,
        DROP COLUMN IF EXISTS moi_accepted
        """)
