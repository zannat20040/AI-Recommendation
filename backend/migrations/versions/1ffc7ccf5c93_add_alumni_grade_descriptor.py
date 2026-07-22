"""add alumni_grade_descriptor to alumni_profiles

Revision ID: 1ffc7ccf5c93
Revises: 01d0cb63ba90
Create Date: 2026-07-21 09:00:00.000000

Qualitative grades (UK Honours classes, Masters Distinction/Merit/Pass,
etc.) were previously extracted nowhere: alumni_cgpa is numeric-only, so a
certificate stating only "First Class Honours" with no numeric CGPA had
that fact correctly not fabricated into a number, but also not captured
at all. Adds alumni_grade_descriptor -- part of the same degree-fact
bundle as alumni_previous_major/alumni_previous_degree_level/alumni_cgpa
(app/services/alumni_merge.py), captured independently of alumni_cgpa,
not instead of it.

Nullable, matching alumni_cgpa's own nullability (the Review Modal has no
required fields).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "1ffc7ccf5c93"
down_revision: str | None = "01d0cb63ba90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE alumni_profiles
        ADD COLUMN alumni_grade_descriptor VARCHAR(255) DEFAULT NULL
        """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE alumni_profiles
        DROP COLUMN IF EXISTS alumni_grade_descriptor
        """)
