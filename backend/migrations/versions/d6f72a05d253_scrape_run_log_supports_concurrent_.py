"""scrape run log supports concurrent stages

Revision ID: d6f72a05d253
Revises: 6babe324d7f8
Create Date: 2026-10-12 20:00:11.573050

Real production report (2026-10): the "Scrape activity" page (migration
5124349c4d23) showed the delta-check stage as the slowest/near-slowest
stage on real runs -- root cause, run_scrape ran chunk_and_tag,
pinecone_upsert, and delta_check strictly sequentially even though
delta_check depends on neither chunks nor the Pinecone upsert (only on
`sources`/`current`, both ready right after fetch_pages). Fixed by running
chunk_and_tag and delta_check concurrently (scraping.py); pinecone_upsert
still waits on chunk_and_tag since it needs the chunk ids.

That means more than one stage can now genuinely be in flight at once, so
the single current_stage/current_stage_started_at column pair (which can
only name ONE running stage) is replaced with current_stages (JSONB list
of {stage, label, started_at}) -- the already-finished stages array is
unaffected, still one completed-stage object appended per stage end.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d6f72a05d253"
down_revision: str | None = "6babe324d7f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE scrape_run_log
            DROP COLUMN current_stage,
            DROP COLUMN current_stage_started_at,
            ADD COLUMN current_stages JSONB NOT NULL DEFAULT '[]'::jsonb
        """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE scrape_run_log
            DROP COLUMN current_stages,
            ADD COLUMN current_stage VARCHAR(40),
            ADD COLUMN current_stage_started_at TIMESTAMP
        """)
