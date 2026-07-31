"""add review_status to student_submission_ai_responses

Revision ID: 9f2a6e1d4b57
Revises: c7f1a94e2b83
Create Date: 2026-07-31 20:00:00.000000

Phase 2 of the admin lead-visibility plan: a counsellor Approve/Flag
decision on one specific stored AI recommendation (not the whole lead --
student_submissions.counsellor_verified already covers that, a separate
concept). NULL means unreviewed, the default for every existing and new
row. Not a CHECK constraint -- this codebase's other free-text status-like
columns (e.g. university_content_chunks.status, .pinecone_status) are
plain VARCHAR with the allowed values documented in a comment, not
enforced in the schema; followed here for consistency.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "9f2a6e1d4b57"
down_revision: str | None = "c7f1a94e2b83"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE student_submission_ai_responses
        ADD COLUMN review_status VARCHAR(20) DEFAULT NULL
        """)


def downgrade() -> None:
    op.execute("ALTER TABLE student_submission_ai_responses DROP COLUMN IF EXISTS review_status")
