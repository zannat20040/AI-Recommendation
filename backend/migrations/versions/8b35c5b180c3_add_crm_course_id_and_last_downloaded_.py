"""add crm course id and last downloaded to course entries

Revision ID: 8b35c5b180c3
Revises: 82f4502070c3
Create Date: 2026-09-26

Two additions for the real-CRM-sync pipeline (app.shabujglobal.com/api),
replacing the earlier name-based matching design:

crm_course_id -- the CRM's OWN stable per-record id (e.g. 46184 from
GET /course-detail). Matching/updating/removal-detection now keys on this,
NOT on (course_name, degree_level) text -- real CRM data confirmed the
same course name can legitimately appear more than once for one
university (verified: University of Strathclyde alone had 9 distinct
course rows sharing one university_id, several with identical-looking
names but different fees) -- CRM's own row id is the only thing that
reliably tells two such rows apart without accidentally merging them.
Nullable: manually-created (source='manual') and any legacy CSV-imported
rows never have one.

last_downloaded_at -- per-course "New"/"Updated" badge tracking. NULL =
never downloaded ("New"). Non-NULL and older than updated_at = "Updated"
(something changed since the last download). Set by the single-course PDF
download endpoint AND the whole-university ZIP endpoint (both hand the
data team a fresh copy, so both count as "picked up").
"""

from collections.abc import Sequence

from alembic import op

revision: str = "8b35c5b180c3"
down_revision: str | None = "82f4502070c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE university_pdf_course_entries
            ADD COLUMN crm_course_id      INTEGER,
            ADD COLUMN last_downloaded_at TIMESTAMP
        """)
    op.execute("""
        CREATE INDEX ix_course_entries_crm_course_id
            ON university_pdf_course_entries (crm_course_id)
            WHERE crm_course_id IS NOT NULL
        """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_course_entries_crm_course_id")
    op.execute("""
        ALTER TABLE university_pdf_course_entries
            DROP COLUMN IF EXISTS crm_course_id,
            DROP COLUMN IF EXISTS last_downloaded_at
        """)
