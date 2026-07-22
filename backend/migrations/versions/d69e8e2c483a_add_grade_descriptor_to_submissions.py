"""add grade_descriptor to student_submissions

Revision ID: d69e8e2c483a
Revises: 1ffc7ccf5c93
Create Date: 2026-07-21 11:00:00.000000

Part 2 of the qualitative-grade support (Part 1 was the alumni pipeline,
migration 1ffc7ccf5c93): the student widget's completeness/threshold logic
now accepts a qualitative grade_descriptor in place of a numeric cgpa --
check_minimum_threshold() requires cgpa OR grade_descriptor, not both.
This column stores whichever (or both) the student/extraction provided.

Nullable, matching cgpa's own nullability.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d69e8e2c483a"
down_revision: str | None = "1ffc7ccf5c93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE student_submissions
        ADD COLUMN grade_descriptor VARCHAR(255) DEFAULT NULL
        """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE student_submissions
        DROP COLUMN IF EXISTS grade_descriptor
        """)
