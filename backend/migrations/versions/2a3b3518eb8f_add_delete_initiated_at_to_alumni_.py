"""add delete_initiated_at to alumni_profiles

Revision ID: 2a3b3518eb8f
Revises: 1f38b54c1a34
Create Date: 2026-08-15 16:19:21.012206

Distinguishes two currently-indistinguishable meanings of
pinecone_status='orphaned' on alumni_profiles: a failed initial story-
embedding upsert (safe to retry -- the row's real Pinecone vector never
existed) vs. delete_alumni_profile()'s Pinecone-delete-succeeded-but-
Postgres-delete-failed path (the row's vector was just REMOVED -- a naive
retry would resurrect a profile mid-deletion, undoing a right-to-erasure
request). Set ONLY by admin_actions.py's _MARK_ALUMNI_PROFILE_ORPHANED
(the delete-failure path); alumni.py's _MARK_ALUMNI_ORPHANED (the failed-
embed path) never touches this column, so it stays the distinguishing
signal between the two.

Nullable, no default -- every existing row is unambiguously "not mid-
delete".
"""

from collections.abc import Sequence

from alembic import op

revision: str = "2a3b3518eb8f"
down_revision: str | None = "1f38b54c1a34"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE alumni_profiles
        ADD COLUMN delete_initiated_at TIMESTAMP DEFAULT NULL
        """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE alumni_profiles
        DROP COLUMN IF EXISTS delete_initiated_at
        """)
