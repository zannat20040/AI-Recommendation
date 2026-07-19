"""add student document-upload pipeline tables (Phase 1)

Revision ID: 82ad01ffa45c
Revises: 6acc0531755d
Create Date: 2026-07-19 16:00:00.000000

Four tables for the widget's new document-upload path (see
docs/roadmap.md Sprint 6/§9.8 design notes):

- student_submissions: the PII-free "training-set" row -- document-derived
  fields (Pass 2/3 extraction+merge, reused from the alumni pipeline) plus
  the manually-filled preference fields, plus an AI-response pair
  (ai_reasoning/ai_model_used) that Phase 2 will populate -- left NULL by
  this migration and Phase 1's pipeline, not backfilled here.
- student_submission_recommendations: one row per AI-recommended
  university. Deliberately created empty -- Phase 2's job, not this one's.
  A join table (not a TEXT[] of ids) so a later-deleted university can't
  leave a silently dangling reference in what's meant to become Stage 2
  training data.
- student_submission_contacts: the counsellor-facing PII extension, 1:1.
- student_submission_documents: raw uploaded files, 1:many. Deliberately
  DOES keep raw documents, unlike the alumni pipeline -- flagged
  divergence, not an oversight (this is a live student's own materials for
  counsellor review, not a stripped-forever third-party historical record).

0 rows anywhere in this migration's tables by definition (they're brand
new) -- no data-loss risk on downgrade.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "82ad01ffa45c"
down_revision: str | None = "6acc0531755d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE student_submissions (
            submission_id          VARCHAR(50) PRIMARY KEY,
            previous_major          VARCHAR(255),
            previous_degree_level    VARCHAR(100),
            cgpa                      FLOAT,
            english_test_type          VARCHAR(20),
            english_test_score          FLOAT,
            work_experience_years        FLOAT,
            publications_count            INT,
            visa_rejection_history          TEXT[],
            cgpa_scale                       FLOAT DEFAULT 4.0,
            desired_degree_level              VARCHAR(100),
            desired_course                      VARCHAR(255),
            budget_annual_gbp                    FLOAT,
            preferred_countries                    TEXT[],
            intake_preference                       VARCHAR(50),
            ai_reasoning                              TEXT,
            ai_model_used                              VARCHAR(100),
            counsellor_verified                          BOOLEAN DEFAULT FALSE,
            created_at                                     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
    op.execute("""
        CREATE TABLE student_submission_recommendations (
            id                    SERIAL PRIMARY KEY,
            submission_id         VARCHAR(50) REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
            master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            rank                  INT NOT NULL,
            UNIQUE (submission_id, master_university_id)
        )
        """)
    op.execute("""
        CREATE TABLE student_submission_contacts (
            submission_id       VARCHAR(50) PRIMARY KEY REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
            name                 VARCHAR(255) NOT NULL,
            email                 VARCHAR(255) NOT NULL,
            phone                  VARCHAR(30) NOT NULL,
            consent_to_contact      BOOLEAN DEFAULT FALSE,
            created_at               TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
    op.execute("""
        CREATE TABLE student_submission_documents (
            document_id         VARCHAR(50) PRIMARY KEY,
            submission_id        VARCHAR(50) REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
            original_filename     TEXT NOT NULL,
            storage_path           TEXT NOT NULL,
            document_type            VARCHAR(30),
            extraction_error          TEXT,
            uploaded_at                 TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS student_submission_documents")
    op.execute("DROP TABLE IF EXISTS student_submission_contacts")
    op.execute("DROP TABLE IF EXISTS student_submission_recommendations")
    op.execute("DROP TABLE IF EXISTS student_submissions")
