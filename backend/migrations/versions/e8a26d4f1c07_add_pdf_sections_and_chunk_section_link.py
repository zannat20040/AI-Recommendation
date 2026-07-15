"""add university_pdf_sections and pdf_section_id on university_chunks

Revision ID: e8a26d4f1c07
Revises: c4d81f2b7e93
Create Date: 2026-07-15 10:00:00.000000

Delta migration for the PDF section review flow added to docs/schema.sql:
- university_pdf_sections holds only the sections an admin selected from a
  PDF's deterministic heading split (mirrors the whitelist UX — candidates are
  never persisted, "remove" flags instead of deleting).
- university_chunks.pdf_section_id links a pdf chunk to the selected section
  it came from, so the cutover completeness check can verify every selected
  section produced staging chunks.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e8a26d4f1c07"
down_revision: str | None = "c4d81f2b7e93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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
    op.execute(
        "ALTER TABLE university_chunks ADD COLUMN pdf_section_id INT REFERENCES university_pdf_sections(id)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE university_chunks DROP COLUMN IF EXISTS pdf_section_id")
    op.execute("DROP TABLE IF EXISTS university_pdf_sections")
