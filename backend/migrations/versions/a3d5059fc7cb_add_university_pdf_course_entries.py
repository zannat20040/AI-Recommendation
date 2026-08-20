"""add university_pdf_course_entries

Revision ID: a3d5059fc7cb
Revises: fb55dee2bac5
Create Date: 2026-08-20 00:00:00.000000

Course-wise PDF data sheet tool: the data team fills a structured form
per course (add/edit/delete); a PDF is generated fresh, in-memory, only
at download time -- never a rendered/stored PDF, never a chunk, never a
Pinecone vector. Deliberately no status column and no soft-delete: this
table feeds nothing downstream (unlike university_whitelist_urls/
university_pdf_sources, which flag because their content cascades into
chunks that need retiring), so a soft-delete flag would be unused
ceremony borrowed from a different problem shape. Delete is a real
DELETE.

`fields` holds everything but course_name/degree_level as one JSONB
blob (CourseEntryFields) -- same "one structured form as one JSONB
column" shape already used for extracted_profile/confirmed_profile/
ai_merged_profile. course_name/degree_level are pulled out as real
columns because they're needed for list display, search, and the PDF
filename without touching the JSONB payload.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a3d5059fc7cb"
down_revision: str | None = "fb55dee2bac5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE university_pdf_course_entries (
            id                    SERIAL PRIMARY KEY,
            master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            course_name           TEXT NOT NULL,
            degree_level          VARCHAR(100) NOT NULL,
            fields                JSONB NOT NULL,
            created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
    op.execute("""
        CREATE INDEX ix_course_entries_university ON university_pdf_course_entries (master_university_id)
        """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS university_pdf_course_entries")
