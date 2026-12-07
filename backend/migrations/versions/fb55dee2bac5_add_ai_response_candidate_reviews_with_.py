"""add ai_response_candidate_reviews with backfill

Revision ID: fb55dee2bac5
Revises: 2a3b3518eb8f
Create Date: 2026-08-16 00:35:37.193281

Per-university approve/flag, replacing the whole-response
student_submission_ai_responses.review_status. Composite-key shape
matches approved_recommendations' own proven (source_ai_response_id,
master_university_id) pattern -- absence of a row means "unreviewed",
same convention as purge_failed_at/delete_initiated_at elsewhere in
this codebase (a real column per state, not embedded JSON).

Backfill: every EXISTING approved/flagged whole-response value maps
onto every one of its candidates -- an already-approved response
starts every one of its candidates as approved, not silently
unreviewed. jsonb_array_elements over response_json->'ranked_candidates',
defensively excluding any element missing master_university_id (older
response_json shapes, see RecordCandidateSummary's own docstring).

student_submission_ai_responses.review_status is deliberately NOT
dropped here -- kept in place, deprecated and unused by new code, as
a rollback path. A later, separate migration removes it once the new
table has been live and trusted.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "fb55dee2bac5"
down_revision: str | None = "2a3b3518eb8f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE ai_response_candidate_reviews (
            ai_response_id        INT NOT NULL REFERENCES student_submission_ai_responses(id) ON DELETE CASCADE,
            master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            review_status         VARCHAR(20) NOT NULL,
            reviewed_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (ai_response_id, master_university_id)
        )
        """)
    op.execute("""
        INSERT INTO ai_response_candidate_reviews
            (ai_response_id, master_university_id, review_status, reviewed_at)
        SELECT ai.id, elem->>'master_university_id', ai.review_status, ai.created_at
        FROM student_submission_ai_responses ai,
             jsonb_array_elements(ai.response_json->'ranked_candidates') AS elem
        WHERE ai.review_status IS NOT NULL
          AND elem->>'master_university_id' IS NOT NULL
          AND EXISTS (
              SELECT 1 FROM university_metadata um
              WHERE um.master_university_id = elem->>'master_university_id'
          )
        ON CONFLICT (ai_response_id, master_university_id) DO NOTHING
        """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_response_candidate_reviews")
