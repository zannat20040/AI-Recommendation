"""simplify approved recommendation staleness, drop snapshot columns

Revision ID: 9c17e9a84bd1
Revises: 73ac78fc1af9
Create Date: 2026-10-16 17:16:37.984506

Real simplification (2026-10, same day as 73ac78fc1af9): that migration's
own "snapshot the requirement at approval time, compare snapshot-vs-
current" design turned out to be solving a harder problem than the real
one. approved_recommendations already stores the student's OWN academic
data (cgpa_percentage/english_test_type/english_test_score) -- there's no
need to remember what the university's requirement USED to be; comparing
that already-stored student data against the university's CURRENT
requirement directly (exactly the same alumnus_meets_current_requirements
check matching_filters.py already uses for alumni) answers the real
question with no extra storage, no snapshot to keep in sync, and the same
logic in exactly one place for both tiers.

These 4 columns were only ever read by the superseded snapshot-comparison
code, never by anything else -- dropping them, not just leaving them
unused, since nothing in this codebase writes a column without a live
reader (same discipline as every other table here).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "9c17e9a84bd1"
down_revision: str | None = "73ac78fc1af9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE approved_recommendations
        DROP COLUMN min_cgpa_required_at_approval,
        DROP COLUMN min_ielts_required_at_approval,
        DROP COLUMN min_pte_required_at_approval,
        DROP COLUMN min_ielts_equivalent_required_at_approval
        """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE approved_recommendations
        ADD COLUMN min_cgpa_required_at_approval FLOAT,
        ADD COLUMN min_ielts_required_at_approval FLOAT,
        ADD COLUMN min_pte_required_at_approval INT,
        ADD COLUMN min_ielts_equivalent_required_at_approval INT
        """)
