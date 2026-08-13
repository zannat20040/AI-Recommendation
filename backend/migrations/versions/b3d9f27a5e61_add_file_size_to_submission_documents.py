"""add file_size_bytes to student_submission_documents

Revision ID: b3d9f27a5e61
Revises: a1c7e5f92d34
Create Date: 2026-08-06 00:00:00.000000

Admin /leads document-download UI (2026-08-06): the real per-document
file size, shown next to each "Download" button. The raw bytes are
already in scope right when a document is saved (student_submissions.py's
upload path), so this is populated going forward at insert time via
len(data) -- no separate read-back needed. Nullable, and deliberately
NOT backfilled for existing rows: doing so would mean re-reading every
already-stored file's real bytes from storage just to populate a UI
label, a real cost with no other benefit. Existing documents show no
size in the UI rather than a guessed one.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b3d9f27a5e61"
down_revision: str | None = "a1c7e5f92d34"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE student_submission_documents ADD COLUMN file_size_bytes INTEGER")


def downgrade() -> None:
    op.execute("ALTER TABLE student_submission_documents DROP COLUMN IF EXISTS file_size_bytes")
