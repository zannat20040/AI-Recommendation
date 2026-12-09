"""add general_fact: facts read from university general pages

Revision ID: e5c8a1f3b9d2
Revises: d4b7f2a91c58
"""

from alembic import op

revision = "e5c8a1f3b9d2"
down_revision = "d4b7f2a91c58"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE general_fact (
            id                    SERIAL PRIMARY KEY,
            master_university_id  VARCHAR(50) NOT NULL
                REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            url                   TEXT NOT NULL,
            normalized_url        TEXT NOT NULL,
            field                 VARCHAR(40) NOT NULL,
            content               JSONB NOT NULL,
            quote                 TEXT NOT NULL,
            degree                VARCHAR(20) NOT NULL DEFAULT 'any',
            intake_month          SMALLINT,
            intake_year           SMALLINT,
            course_ids            JSONB NOT NULL DEFAULT '[]'::jsonb,
            attached              BOOLEAN NOT NULL DEFAULT TRUE,
            created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
    op.execute(
        "CREATE INDEX ix_general_fact_page ON general_fact (master_university_id, normalized_url)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE general_fact")
