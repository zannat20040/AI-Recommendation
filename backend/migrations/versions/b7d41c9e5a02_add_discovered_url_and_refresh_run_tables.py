"""add discovered_url and refresh_run / refresh_run_item tables

Revision ID: b7d41c9e5a02
Revises: a0b2426d0b29
Create Date: 2026-12-05 16:00:00.000000

Phases 4b and 5 of docs/adr-intake-based-courses.md. ADDITIVE.

discovered_url      one row per URL the sitemap discovery ever saw for a university:
                    category (AI, by URL only), lastmod/content_hash for new/changed/gone
                    detection on later runs, and a human state (new -> accepted | ignored;
                    `gone` = no longer in the sitemap, flagged never deleted).
refresh_run         one durable "refresh this university's intakes" job. status
                    queued | running | paused | completed | completed_with_errors | cancelled.
                    The checkpoint lives in the items below, NOT in Celery memory, so a
                    restart/crash/pause resumes exactly where it stopped.
refresh_run_item    one PAGE (url) in a run: pending | running | done | skipped | needs_paste.
                    The unit is the page, not the intake, because one page can describe several
                    courses/intakes and because the admin's paste box is per URL. A run's scope
                    (e.g. only the October 2027 intake) filters which intakes get applied/pushed.
                    The run enqueues ONE selective scrape of every pushed pdf at the end -- a
                    scrape per intake would collide with the per-university scrape lock.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b7d41c9e5a02"
down_revision: str | None = "a0b2426d0b29"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE discovered_url (
            id                    SERIAL PRIMARY KEY,
            master_university_id  VARCHAR(50) NOT NULL
                REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            url                   TEXT NOT NULL,
            normalized_url        TEXT NOT NULL,
            category              VARCHAR(30) NOT NULL DEFAULT 'other',
            course_name_hint      TEXT,
            lastmod               VARCHAR(40),
            content_hash          VARCHAR(64),
            state                 VARCHAR(20) NOT NULL DEFAULT 'new'
                CHECK (state IN ('new', 'accepted', 'ignored', 'gone')),
            last_ingested_at      TIMESTAMP,
            first_seen_at         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_seen_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_discovered_url UNIQUE (master_university_id, normalized_url)
        )
        """)
    op.execute(
        "CREATE INDEX ix_discovered_url_university_state "
        "ON discovered_url (master_university_id, state, category)"
    )

    op.execute("""
        CREATE TABLE refresh_run (
            id                    SERIAL PRIMARY KEY,
            master_university_id  VARCHAR(50) NOT NULL
                REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            status                VARCHAR(30) NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'running', 'paused', 'completed',
                                  'completed_with_errors', 'cancelled')),
            pause_reason          TEXT,
            mode                  VARCHAR(20) NOT NULL DEFAULT 'refresh'
                CHECK (mode IN ('refresh', 'ingest')),
            scope                 JSONB NOT NULL DEFAULT '{}'::jsonb,
            result                JSONB NOT NULL DEFAULT '{}'::jsonb,
            task_id               VARCHAR(100),
            created_by            VARCHAR(100),
            created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            started_at            TIMESTAMP,
            finished_at           TIMESTAMP,
            updated_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
    op.execute(
        "CREATE INDEX ix_refresh_run_university ON refresh_run (master_university_id, created_at DESC)"
    )

    op.execute("""
        CREATE TABLE refresh_run_item (
            id            SERIAL PRIMARY KEY,
            run_id        INTEGER NOT NULL REFERENCES refresh_run(id) ON DELETE CASCADE,
            url           TEXT NOT NULL,
            normalized_url TEXT NOT NULL,
            position      INTEGER NOT NULL,
            state         VARCHAR(20) NOT NULL DEFAULT 'pending'
                CHECK (state IN ('pending', 'running', 'done', 'skipped', 'needs_paste')),
            error_class   VARCHAR(30),
            error_detail  TEXT,
            attempts      INTEGER NOT NULL DEFAULT 0,
            result        JSONB NOT NULL DEFAULT '{}'::jsonb,
            started_at    TIMESTAMP,
            finished_at   TIMESTAMP,
            CONSTRAINT uq_refresh_run_item UNIQUE (run_id, normalized_url)
        )
        """)
    op.execute("CREATE INDEX ix_refresh_run_item_run ON refresh_run_item (run_id, state, position)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS refresh_run_item")
    op.execute("DROP TABLE IF EXISTS refresh_run")
    op.execute("DROP TABLE IF EXISTS discovered_url")
