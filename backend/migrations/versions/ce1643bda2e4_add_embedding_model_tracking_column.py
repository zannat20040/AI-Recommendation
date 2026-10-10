"""add embedding_model tracking column

Revision ID: ce1643bda2e4
Revises: 132112d6e6f4
Create Date: 2026-10-10 18:24:33.986672

2026-10 Pinecone embedding-quota incident (roadmap §9.51/§9.52): without
this, app/services/embedding_migration.py's "re-embed everything via
Gemini" admin action has no way to tell "already migrated to Gemini"
apart from "still on the old Pinecone-hosted multilingual-e5-large
vectors" -- both read as pinecone_status='synced' today, since that
column only ever tracked Postgres<->Pinecone sync, never WHICH model
produced the vector. Without this, every run re-embeds and re-upserts
every eligible row again, real token cost for zero benefit on a repeat
run (the product owner's own concern, raised live).

Defaults to 'pinecone-e5' (a real, accurate description of every vector
already in Pinecone before this migration exists) rather than NULL, so
an unmigrated row is never ambiguous with a not-yet-backfilled one.
embedding_migration.py's own UPDATE statements are the only thing that
ever writes 'gemini' -- see that module for the skip-already-migrated
read side.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "ce1643bda2e4"
down_revision: str | None = "132112d6e6f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("university_chunks", "alumni_profiles", "approved_recommendations")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "embedding_model",
                sa.String(length=20),
                nullable=False,
                server_default="pinecone-e5",
            ),
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "embedding_model")
