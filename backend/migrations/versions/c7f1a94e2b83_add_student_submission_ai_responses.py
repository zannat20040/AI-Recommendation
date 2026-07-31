"""add student_submission_ai_responses table

Revision ID: c7f1a94e2b83
Revises: b4f8a2d6e910
Create Date: 2026-07-31 18:00:00.000000

Phase 1 of the admin lead-visibility plan (real, documented gap this
migration starts closing): persists the FULL real MatchResult (path,
opening_message, closing_advice, ranked_candidates -- justification/
meets_threshold/alumni_id included -- improvement_advice) as JSONB,
linked to the real submission_id both widget flows now share.

Deliberately a SEPARATE table from the existing (still Phase-2-reserved,
still empty) student_submission_recommendations join table -- that one is
"one row per recommended university" (a future searchable-corpus shape,
see the later approve/flag-workflow phases of this plan); this one is
"one row per real AI response, whole JSON blob," a different concern.
Multiple rows per submission_id are allowed by design (a student can
re-run /matching/search more than once for the same submission -- e.g.
the widget's own "Try again" retry button -- each real call gets its own
row, never overwritten, so the real history stays intact for admin
review).

ON DELETE CASCADE mirrors every other student_submission_* child table.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c7f1a94e2b83"
down_revision: str | None = "b4f8a2d6e910"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE student_submission_ai_responses (
            id SERIAL PRIMARY KEY,
            submission_id VARCHAR(50) NOT NULL
                REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
            response_json JSONB NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
    op.execute("""
        CREATE INDEX idx_student_submission_ai_responses_submission_id
        ON student_submission_ai_responses (submission_id)
        """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS student_submission_ai_responses")
