"""add approved_recommendations table

Revision ID: b6f3e08c9a17
Revises: e4f7a29c831d
Create Date: 2026-08-02 09:00:00.000000

3rd matching tier corpus (docs/roadmap.md §9.15, picked up now that real
`approved` rows exist). Shaped like alumni_profiles closely enough to reuse
matching.py's existing alumni-side hard-filter/closeness-check code paths --
NOT the still-empty student_submission_recommendations join table, which is
reserved for a different, still-unbuilt mechanism per its own migration
comment.

One row per (approved ai_response, one of its ranked_candidates'
universities) -- an ai_response's review_status is set on the WHOLE
recommendation, not per-candidate, so approving one response with several
ranked_candidates can seed several real precedents, each independently
searchable, mirroring one-row-per-real-outcome the same way alumni_profiles
does.

cgpa_percentage is pre-normalized at write time using the SOURCE student's
own real, known cgpa_scale (student_submissions.cgpa_scale) -- unlike
alumni_cgpa, which has no stored scale at all and needs matching.py's own
_infer_cgpa_percentage guess. Real data means no guess is needed here.

pinecone_status mirrors alumni_profiles' own synced|orphaned convention
exactly (plain VARCHAR, no CHECK constraint, same as every other status
column in this codebase) -- gated at read time in the new hard-filter
predicate, never a live Pinecone delete. UNIQUE (source_ai_response_id,
master_university_id) makes re-approval (or a later re-flag-then-re-approve)
idempotent per candidate university, rather than accumulating duplicate rows.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "b6f3e08c9a17"
down_revision: str | None = "e4f7a29c831d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE approved_recommendations (
            id VARCHAR(50) PRIMARY KEY,
            source_ai_response_id INTEGER NOT NULL
                REFERENCES student_submission_ai_responses(id) ON DELETE CASCADE,
            submission_id VARCHAR(50) NOT NULL
                REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
            master_university_id VARCHAR(50) NOT NULL
                REFERENCES university_metadata(master_university_id),
            previous_major VARCHAR(255),
            previous_degree_level VARCHAR(100),
            cgpa_percentage FLOAT,
            grade_descriptor VARCHAR(255),
            english_test_type VARCHAR(20),
            english_test_score FLOAT,
            nationality VARCHAR(100),
            current_residence_country VARCHAR(100),
            pinecone_status VARCHAR(20) DEFAULT 'synced',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (source_ai_response_id, master_university_id)
        )
    """)
    op.execute(
        "CREATE INDEX ix_approved_recommendations_pinecone_status "
        "ON approved_recommendations (pinecone_status)"
    )
    op.execute(
        "CREATE INDEX ix_approved_recommendations_master_university_id "
        "ON approved_recommendations (master_university_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS approved_recommendations")
