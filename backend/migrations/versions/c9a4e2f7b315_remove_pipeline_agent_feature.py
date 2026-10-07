"""remove the pipeline agent feature entirely

Revision ID: c9a4e2f7b315
Revises: b2e74f1a9c06
Create Date: 2026-10-07 00:00:00.000000

Product decision (2026-10-07): the fully-autonomous, zero-human-checkpoint
pipeline agent (CRM sync -> fuzzy mapping -> AI web research for missing
fields -> scrape -> cutover -> cleanup) is being removed entirely in favor
of a safer, human-reviewed flow -- CRM sync still auto-uploads new/updated
courses for scrape, but a human on the data team reviews and triggers the
actual scrape/publish themselves (see course_entry_import.py and
overview.py's new courses-pending-scrape count).

This migration is a forward-only undo of both f1a9c3d7e825 and
b2e74f1a9c06 -- both already shipped to a real, shared database (local dev
and production), so those two files are kept in place as history rather
than deleted/edited; this is the standard safe way to reverse an
already-applied migration. Nothing here is itself reversible further back
(downgrade() recreates the dropped objects empty, matching their original
shape, but any real data in them -- audit log rows, researched-field
values, consecutive-miss counters -- is gone for good once this runs).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c9a4e2f7b315"
down_revision: str | None = "b2e74f1a9c06"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM admin_role_permissions WHERE role_id = 'admin' "
        "AND permission_key IN ('pipeline_agent:read', 'pipeline_agent:write')"
    )
    op.execute("DROP TABLE IF EXISTS pipeline_agent_field_research_log")
    op.execute("DROP TABLE IF EXISTS pipeline_agent_stage_log")
    op.execute("DROP TABLE IF EXISTS pipeline_agent_university_runs")
    op.execute("DROP TABLE IF EXISTS pipeline_agent_runs")
    op.execute(
        "ALTER TABLE university_pdf_course_entries DROP COLUMN IF EXISTS consecutive_missed_syncs"
    )
    op.execute("ALTER TABLE university_metadata DROP COLUMN IF EXISTS official_website_url")


def downgrade() -> None:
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
    op.execute(
        "INSERT INTO admin_role_permissions (role_id, permission_key) "
        "VALUES ('admin', 'pipeline_agent:read'), ('admin', 'pipeline_agent:write')"
    )
