"""defer pdf chunking to scrape time, drop sections table

Revision ID: 1f38b54c1a34
Revises: c1f262c34a4d
Create Date: 2026-08-15 09:12:00.000000

Supersedes c1f262c34a4d before it ever reached real (production) data.
That migration replaced storage_path with candidate_sections (a
heading/chunk split computed at upload) -- this migration goes further:
upload now stores ONLY the raw extracted text, and chunking is deferred
to scrape time, mirroring how a URL's markdown is chunked at scrape time
too, not at whitelist-add time. There is no more "review/select sections"
step, so there is no more need for a per-chunk row distinct from
university_chunks itself -- university_pdf_sections is dropped entirely,
and university_chunks.pdf_id (already a real, independent column) becomes
the sole PDF-side identity key, exactly mirroring source_url for URLs.

Zero production PDFs exist today (confirmed). The dev DB's own real rows
(10 university_pdf_sources rows, 61 university_pdf_sections rows, 63
university_chunks rows carrying a real pdf_section_id) are all from this
session's own manual/smoke testing -- extracted_text is backfilled with
an empty string placeholder (no raw text was ever stored for these rows
under the old design; reconstructing it isn't meaningful for throwaway
test data), and pdf_section_id is simply dropped from the 63 affected
chunk rows -- they keep their real pdf_id, so they remain correctly
identified as PDF-sourced, just without the now-meaningless finer-grained
section link.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "1f38b54c1a34"
down_revision: str | None = "c1f262c34a4d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_chunks DROP COLUMN pdf_section_id")
    op.execute("ALTER TABLE university_pdf_sources ADD COLUMN extracted_text TEXT")
    op.execute("UPDATE university_pdf_sources SET extracted_text = '' WHERE extracted_text IS NULL")
    op.execute("ALTER TABLE university_pdf_sources ALTER COLUMN extracted_text SET NOT NULL")
    op.execute("ALTER TABLE university_pdf_sources DROP COLUMN candidate_sections")
    op.execute("DROP TABLE university_pdf_sections")


def downgrade() -> None:
    # Lossy: real extracted_text content and the per-chunk section
    # identity are both gone -- same accepted-lossy-downgrade convention
    # as c1f262c34a4d/a7e21d9c4f60. The recreated table is empty; there
    # is no real data to backfill into it.
    op.execute("""
        CREATE TABLE university_pdf_sections (
            id                    SERIAL PRIMARY KEY,
            pdf_id                VARCHAR(50) REFERENCES university_pdf_sources(pdf_id) ON DELETE CASCADE,
            master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            section_index         INT NOT NULL,
            heading               TEXT,
            content               TEXT NOT NULL,
            data_type             VARCHAR(100),
            status                VARCHAR(20) DEFAULT 'active',
            added_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (pdf_id, section_index)
        )
    """)
    op.execute("ALTER TABLE university_pdf_sources ADD COLUMN candidate_sections JSONB")
    op.execute(
        "UPDATE university_pdf_sources SET candidate_sections = '[]'::jsonb "
        "WHERE candidate_sections IS NULL"
    )
    op.execute("ALTER TABLE university_pdf_sources ALTER COLUMN candidate_sections SET NOT NULL")
    op.execute("ALTER TABLE university_pdf_sources DROP COLUMN extracted_text")
    op.execute("ALTER TABLE university_chunks ADD COLUMN pdf_section_id INT")
    op.execute(
        "ALTER TABLE university_chunks ADD CONSTRAINT university_chunks_pdf_section_id_fkey "
        "FOREIGN KEY (pdf_section_id) REFERENCES university_pdf_sections(id)"
    )
