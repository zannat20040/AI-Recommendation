"""pdf candidate sections replace disk storage

Revision ID: c1f262c34a4d
Revises: 54b86bdbec58
Create Date: 2026-08-14 22:35:29.064133

Extract-then-discard redesign: university PDFs are no longer written to
local disk at all (app/services/pdf_sources.py's save_pdf() now extracts
text and splits it into heading-based candidate sections in-memory, right
at upload). university_pdf_sources.candidate_sections (JSONB) persists
that split -- exactly the list[SplitSection] shape save_pdf() already
computes -- so the Review Sections flow (pdf_sections.py) reads it back
instead of re-deriving it live from a stored file every request.

storage_path is dropped -- there is no file behind it anymore. Production
has zero rows in this table today, so no real backfill is needed there;
the dev DB's own 8 existing test rows (real files created by this
session's own manual testing) get an empty '[]' placeholder, since their
real candidate splits were never persisted and re-deriving them here would
require re-reading files this migration has no business touching.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c1f262c34a4d"
down_revision: str | None = "54b86bdbec58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_pdf_sources ADD COLUMN candidate_sections JSONB")
    op.execute(
        "UPDATE university_pdf_sources SET candidate_sections = '[]'::jsonb "
        "WHERE candidate_sections IS NULL"
    )
    op.execute("ALTER TABLE university_pdf_sources ALTER COLUMN candidate_sections SET NOT NULL")
    op.execute("ALTER TABLE university_pdf_sources DROP COLUMN storage_path")


def downgrade() -> None:
    # Lossy: the real storage_path/file behind any existing row is gone --
    # same accepted-lossy-downgrade convention as a7e21d9c4f60's own
    # cgpa/ielts sentinel backfill. This placeholder is deliberately
    # unresolvable (no real file exists at it) rather than silently
    # pretending a real one does.
    op.execute("ALTER TABLE university_pdf_sources ADD COLUMN storage_path TEXT")
    op.execute(
        "UPDATE university_pdf_sources SET storage_path = 'local://unknown-' || pdf_id || '.pdf' "
        "WHERE storage_path IS NULL"
    )
    op.execute("ALTER TABLE university_pdf_sources ALTER COLUMN storage_path SET NOT NULL")
    op.execute("ALTER TABLE university_pdf_sources DROP COLUMN candidate_sections")
