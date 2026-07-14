"""add university_metadata_staging

Revision ID: 7c41e9a0b3d5
Revises: 2f55ab2d8360
Create Date: 2026-07-14 21:10:00.000000

Delta migration for the staged-metadata table added to docs/schema.sql.
The scrape task writes proposed metadata changes here; the live
university_metadata row is only updated at Sprint 3 cutover.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "7c41e9a0b3d5"
down_revision: str | None = "2f55ab2d8360"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE university_metadata_staging (
            id                    SERIAL PRIMARY KEY,
            master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            proposed_changes      JSONB NOT NULL,
            model_used            VARCHAR(100),
            created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS university_metadata_staging")
