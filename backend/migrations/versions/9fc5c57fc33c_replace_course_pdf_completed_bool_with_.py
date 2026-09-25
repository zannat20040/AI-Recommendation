"""replace course pdf completed bool with three state status

Revision ID: 9fc5c57fc33c
Revises: 8b35c5b180c3
Create Date: 2026-09-26

course_pdf_completed (boolean) -> course_pdf_status ('pending' |
'partially_complete' | 'complete'), fully computed/derived, never manually
forced to a state the underlying data doesn't support:
  - 'pending': at least one course entry has ZERO of its counted fields
    filled (fresh off a sync, nobody has touched it yet)
  - 'partially_complete': every course has at least SOME data, but not
    every course is 100% filled
  - 'complete': every course's every counted field is filled -- the ONLY
    way to reach this state; there is deliberately no override that can
    claim 'complete' when the data doesn't back it up

Recomputed by app.services.course_entries on every course
create/update/delete, same trigger points _RESET_COURSE_PDF_STATUS already
used -- this migration only changes the column shape, not when it's
written.

course_pdf_downloaded is untouched: it's a separate, coarser concept (has
the whole-university ZIP ever been grabbed), distinct from the new
per-course last_downloaded_at ("New"/"Updated" badges) added in
8b35c5b180c3.

No backward-compat shim for the old boolean -- this is an internal admin
tool, nothing external depends on the old shape, and every real caller
(course_entries.py, the picker query, the frontend) is updated in the same
change.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "9fc5c57fc33c"
down_revision: str | None = "8b35c5b180c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE university_metadata
            ADD COLUMN course_pdf_status VARCHAR(20) NOT NULL DEFAULT 'pending'
        """)
    # Best-effort carry-over: a university previously marked complete=TRUE
    # starts 'complete' after the migration rather than dropping back to
    # 'pending' -- the very next course create/update/delete recomputes it
    # for real anyway, this is just a reasonable starting point.
    op.execute("""
        UPDATE university_metadata SET course_pdf_status = 'complete' WHERE course_pdf_completed = TRUE
        """)
    op.execute("ALTER TABLE university_metadata DROP COLUMN course_pdf_completed")


def downgrade() -> None:
    op.execute("""
        ALTER TABLE university_metadata
            ADD COLUMN course_pdf_completed BOOLEAN NOT NULL DEFAULT FALSE
        """)
    op.execute("""
        UPDATE university_metadata SET course_pdf_completed = TRUE WHERE course_pdf_status = 'complete'
        """)
    op.execute("ALTER TABLE university_metadata DROP COLUMN course_pdf_status")
