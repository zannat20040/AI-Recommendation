"""add has_late_append to alumni_batches

Revision ID: 1abbac78c028
Revises: 43a6fb97508b
Create Date: 2026-07-17 16:00:00.000000

Name-sharing across a batch's documents (app/services/pii.py
detect_names()/redact_pii(extra_names=...)) only runs across files
processed together in ONE bulk_upload/add_documents call, by design --
raw text from an earlier call is never persisted, so a later append has
nothing to cross-check its files against for the documents already in the
batch. has_late_append flags a batch the first time this gap is hit (any
POST .../documents call landing on a batch that already had documents),
driving a review-modal warning telling staff to double-check the newly
added document(s) by hand. This is a UX safeguard, not a fix -- the
underlying limitation is accepted-as-is (see memory / PR notes), so the
flag is never retroactively cleared once set.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "1abbac78c028"
down_revision: str | None = "43a6fb97508b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE alumni_batches ADD COLUMN has_late_append BOOLEAN NOT NULL DEFAULT FALSE"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE alumni_batches DROP COLUMN IF EXISTS has_late_append")
