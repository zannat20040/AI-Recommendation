"""add alumni_staging table and pinecone_status on alumni_profiles

Revision ID: d7c25a9e4f83
Revises: b9e04f6a3d21
Create Date: 2026-07-17 10:00:00.000000

Delta migration for the Sprint 5 alumni pipeline added to docs/schema.sql:
- alumni_staging holds PII-redacted document text (pass 1 output — raw files
  are never persisted) plus the LLM-extracted and staff-confirmed profiles.
- alumni_profiles.pinecone_status marks rows whose story-embedding upsert
  failed and needs a retry (same synced | orphaned vocabulary as chunks).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d7c25a9e4f83"
down_revision: str | None = "b9e04f6a3d21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE alumni_staging (
            upload_id            VARCHAR(50) PRIMARY KEY,
            original_filename    TEXT NOT NULL,
            redacted_text        TEXT NOT NULL,
            pii_redactions       INT DEFAULT 0,
            extracted_profile    JSONB NOT NULL,
            extraction_error     TEXT,
            confirmed_profile    JSONB,
            review_status        VARCHAR(20) DEFAULT 'pending_review',
            alumni_id            VARCHAR(50) REFERENCES alumni_profiles(alumni_id),
            created_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            reviewed_at          TIMESTAMP,
            stored_at            TIMESTAMP
        )
        """)
    op.execute(
        "ALTER TABLE alumni_profiles ADD COLUMN pinecone_status VARCHAR(20) DEFAULT 'synced'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN IF EXISTS pinecone_status")
    op.execute("DROP TABLE IF EXISTS alumni_staging")
