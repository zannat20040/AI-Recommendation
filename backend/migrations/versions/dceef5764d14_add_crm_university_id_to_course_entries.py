"""add crm university id to course entries

Revision ID: dceef5764d14
Revises: f7c59e85796b
Create Date: 2026-09-27

Distinct from crm_course_id (migration 8b35c5b180c3, which record this
is) -- crm_university_id records which real-world CRM university a
course entry came from, independent of which PRODUCTION university
(master_university_id) it's currently attached to.

Real incident this fixes (2026-09-27): an admin mapped CRM's "University
of Edinburgh" (crm_university_id 34) to the wrong production row
("Edinburgh Napier University", a different real institution), and there
was no way to precisely find "every course that actually came from CRM
group 34" afterward if they later corrected the mapping -- only "every
crm-sourced course currently sitting under this production university",
which could be wrong (if the mistake was already committed) or
incomplete (if a university legitimately maps to more than one CRM
group over time). With this column, course_entry_import.update_mapping
can delete exactly the right rows -- wherever they're currently sitting
-- the moment a group's mapping changes to a different university, and
a fresh sync/commit recreates them correctly under the corrected one.
Manually-created (source='manual') rows never get this set, so they are
never touched by that cleanup.

Nullable: manually-created and any legacy pre-real-CRM rows never have
one.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "dceef5764d14"
down_revision: str | None = "f7c59e85796b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE university_pdf_course_entries
            ADD COLUMN crm_university_id INTEGER
        """)
    op.execute("""
        CREATE INDEX ix_course_entries_crm_university_id
            ON university_pdf_course_entries (crm_university_id)
            WHERE crm_university_id IS NOT NULL
        """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_course_entries_crm_university_id")
    op.execute("""
        ALTER TABLE university_pdf_course_entries
            DROP COLUMN IF EXISTS crm_university_id
        """)
