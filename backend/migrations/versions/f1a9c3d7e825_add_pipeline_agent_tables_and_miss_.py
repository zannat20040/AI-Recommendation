"""add pipeline agent tables, miss counter, and official_website_url

Revision ID: f1a9c3d7e825
Revises: 35a0a061ee7c
Create Date: 2026-10-04 00:00:00.000000

Rebased (2026-10-06) onto 35a0a061ee7c (originally 36ea5bdbdff3) -- main grew
one independent migration (5124349c4d23/35a0a061ee7c, scrape-run-log +
permission key) on the same branch point while this was in progress on its
own feature branch. No schema overlap with that migration, so this is a
plain down_revision rebase, not a real merge migration.

Three independent additions for the autonomous "pipeline agent" feature
(on-demand, zero-checkpoint CRM-to-live automation):

1. university_metadata.official_website_url -- explicit, admin-settable
   source of truth for the domain the agent's missing-field web research
   restricts its searches to (site:<domain> ...), instead of guessing from
   a whitelist URL. Nullable, same status as country/city (not yet
   captured by any existing flow, backfilled by hand where known).

2. university_pdf_course_entries.consecutive_missed_syncs -- today's
   pending_removal boolean (app/services/course_entries.py's
   _MARK_CRM_MISSING/_MARK_CRM_SEEN) is overwritten in place every sync
   with no history, so "3 consecutive misses" (the agent's auto-delete
   threshold) can't be derived without a real counter. Only the agent's
   cleanup stage reads this -- the existing manual commit flow's "human
   confirms, never auto-deletes" behavior is unchanged.

3. Four new append-only audit tables for the agent's own run history,
   since a fully-autonomous run has no in-run human checkpoint to review
   anything against -- pipeline_agent_runs (one row per triggered run),
   pipeline_agent_university_runs (one row per run x university),
   pipeline_agent_stage_log (chronological per-stage events), and
   pipeline_agent_field_research_log (one row per researched field, with
   its source URL/evidence/confidence -- the provenance an admin reviews
   after the fact, since nothing reviews it during the run itself).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f1a9c3d7e825"
down_revision: str | None = "35a0a061ee7c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_metadata ADD COLUMN official_website_url VARCHAR(500)")
    op.execute(
        "ALTER TABLE university_pdf_course_entries "
        "ADD COLUMN consecutive_missed_syncs INT NOT NULL DEFAULT 0"
    )
    op.execute("""
        CREATE TABLE pipeline_agent_runs (
            run_id                 VARCHAR(50) PRIMARY KEY,
            celery_task_id         VARCHAR(64) NOT NULL,
            requested_by           VARCHAR(50) NOT NULL REFERENCES admin_users(user_id),
            target_university_ids  TEXT[] NOT NULL,
            status                 VARCHAR(20) NOT NULL DEFAULT 'running',
            error                  TEXT,
            started_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at            TIMESTAMP
        )
        """)
    op.execute("""
        CREATE TABLE pipeline_agent_university_runs (
            id                    SERIAL PRIMARY KEY,
            run_id                VARCHAR(50) NOT NULL REFERENCES pipeline_agent_runs(run_id) ON DELETE CASCADE,
            master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            status                VARCHAR(20) NOT NULL DEFAULT 'running',
            summary                JSONB,
            error                  TEXT,
            started_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at            TIMESTAMP
        )
        """)
    op.execute("""
        CREATE TABLE pipeline_agent_stage_log (
            id                    SERIAL PRIMARY KEY,
            run_id                VARCHAR(50) NOT NULL REFERENCES pipeline_agent_runs(run_id) ON DELETE CASCADE,
            master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            stage                 VARCHAR(30) NOT NULL,
            outcome               VARCHAR(20) NOT NULL,
            detail                JSONB NOT NULL DEFAULT '{}',
            created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
    op.execute(
        "CREATE INDEX ix_pipeline_agent_stage_log_run ON pipeline_agent_stage_log (run_id, created_at)"
    )
    op.execute("""
        CREATE TABLE pipeline_agent_field_research_log (
            id                    SERIAL PRIMARY KEY,
            run_id                VARCHAR(50) NOT NULL REFERENCES pipeline_agent_runs(run_id) ON DELETE CASCADE,
            master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            course_entry_id       INT REFERENCES university_pdf_course_entries(id) ON DELETE SET NULL,
            field_path            VARCHAR(100) NOT NULL,
            outcome               VARCHAR(20) NOT NULL,
            value_json            JSONB,
            source_url            TEXT,
            evidence              TEXT,
            confidence            FLOAT,
            created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
    op.execute(
        "CREATE INDEX ix_pipeline_agent_field_research_log_run "
        "ON pipeline_agent_field_research_log (run_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pipeline_agent_field_research_log")
    op.execute("DROP TABLE IF EXISTS pipeline_agent_stage_log")
    op.execute("DROP TABLE IF EXISTS pipeline_agent_university_runs")
    op.execute("DROP TABLE IF EXISTS pipeline_agent_runs")
    op.execute(
        "ALTER TABLE university_pdf_course_entries DROP COLUMN IF EXISTS consecutive_missed_syncs"
    )
    op.execute("ALTER TABLE university_metadata DROP COLUMN IF EXISTS official_website_url")
