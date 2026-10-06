"""add scrape run log

Revision ID: 5124349c4d23
Revises: 36ea5bdbdff3
Create Date: 2026-10-06 16:40:56.988035

Per-run stage timing for scraping.run_scrape -- real production report
(2026-10): scraping went slow for a specific university with no way for an
admin to see WHERE the time went (fetch, chunk+tag, Pinecone upsert, delta
check) without SSH/log access. One row per Celery scrape_university run,
written directly by run_scrape at each of its own already-existing stage
boundaries -- current_stage/current_stage_started_at give live "which stage
is it on right now", stages (JSONB, one completed-stage object appended per
stage) gives the historical per-stage duration breakdown once a run (or a
stage within it) finishes, so a slow run can be diagnosed after the fact
too, not just watched live.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "5124349c4d23"
down_revision: str | None = "36ea5bdbdff3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE scrape_run_log (
            id                        BIGSERIAL PRIMARY KEY,
            task_id                   VARCHAR(64) NOT NULL UNIQUE,
            master_university_id      VARCHAR(50) NOT NULL
                                       REFERENCES university_metadata(master_university_id)
                                       ON DELETE CASCADE,
            scrape_type               VARCHAR(20) NOT NULL DEFAULT 'full',
            status                    VARCHAR(20) NOT NULL DEFAULT 'running',
            started_at                TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at               TIMESTAMP,
            current_stage             VARCHAR(40),
            current_stage_started_at  TIMESTAMP,
            stages                    JSONB NOT NULL DEFAULT '[]'::jsonb,
            error                     TEXT,
            result                    JSONB
        )
        """)
    op.execute("""
        CREATE INDEX ix_scrape_run_log_university_started
        ON scrape_run_log (master_university_id, started_at DESC)
        """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS scrape_run_log")
