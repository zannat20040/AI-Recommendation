"""add course_pdf_completed and course_pdf_downloaded to university_metadata

Revision ID: e92e51fc5133
Revises: e9ad27ed7bcb
Create Date: 2026-08-21 11:24:20.261516

Deliberately NOT NULL DEFAULT FALSE -- unlike this table's other boolean
flags (moi_allowed, ielts_equivalent_allowed, scholarship_available),
all DEFAULT NULL because NULL there means "unconfirmed data, don't
filter on this" (the matching engine's own NULL convention). These two
are pure staff-workflow state: FALSE is a real, known value ("not yet
marked"), never "unknown" -- so NULL would be the wrong default here,
not a stricter version of the same thing.

Both are reset to FALSE by app.services.course_entries on every
create/update/delete of a course entry for that university (same
transaction as the mutation) -- a stale "Completed"/"Downloaded" status
surviving changed course data is the exact failure this guards against.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e92e51fc5133"
down_revision: str | None = "e9ad27ed7bcb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE university_metadata "
        "ADD COLUMN course_pdf_completed BOOLEAN NOT NULL DEFAULT FALSE, "
        "ADD COLUMN course_pdf_downloaded BOOLEAN NOT NULL DEFAULT FALSE"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE university_metadata "
        "DROP COLUMN IF EXISTS course_pdf_completed, "
        "DROP COLUMN IF EXISTS course_pdf_downloaded"
    )
