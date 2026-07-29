"""add detected_program_tags to chunks

Revision ID: 9efc642a4767
Revises: e2b9a71f4c86
Create Date: 2026-07-29 19:51:34.471913

Delta migration for the detected_program_tags column added to docs/schema.sql
(Sprint 8 Part B). Populated by a per-chunk LLM classification call at
chunking time (backend/app/services/chunk_tagging.py) -- every program a
chunk names, or an empty/NULL array for general, university-wide content
(how to apply, accommodation, etc.), which is a valid and common case, not
an error. Mirrored into the university Pinecone index's vector metadata as
an array field; used by matching.py's grounding-chunk re-rank step, never
as a hard Pinecone metadata filter (real-investigated: Pinecone filters are
exact-match only, and this project's tags are free-text LLM output with no
controlled vocabulary, so a hard filter would silently drop real matches
whenever tag phrasing varies).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "9efc642a4767"
down_revision: str | None = "e2b9a71f4c86"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_chunks ADD COLUMN detected_program_tags TEXT[]")


def downgrade() -> None:
    op.execute("ALTER TABLE university_chunks DROP COLUMN IF EXISTS detected_program_tags")
