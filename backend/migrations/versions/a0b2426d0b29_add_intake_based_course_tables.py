"""add intake-based course tables (course, course_intake, course_source, history)

Revision ID: a0b2426d0b29
Revises: 7c85484d8c9b
Create Date: 2026-12-05 13:00:00.000000

Phase 1 of docs/adr-intake-based-courses.md. PURELY ADDITIVE: nothing in
the existing course-entry tables (university_pdf_course_entries and friends)
is touched, so this can sit next to the old model until the old flow is
retired in the last phase.

course            stable identity: (university, normalized name, degree, campus, study mode)
course_intake     the unit of data AND of refresh: (course, month, year); `data` is the
                  narrative-first intake payload (see app/services/courses.py IntakeData)
course_source     every URL a course's data came from (many courses <-> many pages)
course_intake_history  per-change audit diff

Deliberately NOT here: a chunk-level intake_id on university_chunks. The
existing scrape/cutover is already per-source (pdf_id / source_url), so one
university_pdf_sources row per intake (course_intake.pushed_pdf_source_id)
gives exact per-intake replacement without touching the chunk table.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a0b2426d0b29"
down_revision: str | None = "7c85484d8c9b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE course (
            id                    SERIAL PRIMARY KEY,
            master_university_id  VARCHAR(50) NOT NULL
                REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
            course_name           TEXT NOT NULL,
            degree_level          VARCHAR(100) NOT NULL,
            campus                VARCHAR(255) NOT NULL DEFAULT '',
            study_mode            VARCHAR(100) NOT NULL DEFAULT '',
            duration              VARCHAR(255) NOT NULL DEFAULT '',
            identity_key          TEXT NOT NULL,
            ai_created            BOOLEAN NOT NULL DEFAULT FALSE,
            needs_review          BOOLEAN NOT NULL DEFAULT FALSE,
            created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_course_identity UNIQUE (master_university_id, identity_key)
        )
        """)
    op.execute("CREATE INDEX ix_course_university ON course (master_university_id)")

    op.execute("""
        CREATE TABLE course_intake (
            id                     SERIAL PRIMARY KEY,
            course_id              INTEGER NOT NULL REFERENCES course(id) ON DELETE CASCADE,
            intake_month           SMALLINT NOT NULL CHECK (intake_month BETWEEN 1 AND 12),
            intake_year            SMALLINT NOT NULL CHECK (intake_year BETWEEN 2000 AND 2100),
            status                 VARCHAR(20) NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'inactive')),
            inactive_reason        TEXT,
            inactive_at            TIMESTAMP,
            data                   JSONB NOT NULL DEFAULT '{}'::jsonb,
            field_provenance       JSONB NOT NULL DEFAULT '{}'::jsonb,
            pushed_pdf_source_id   VARCHAR(50)
                REFERENCES university_pdf_sources(pdf_id) ON DELETE SET NULL,
            pushed_at              TIMESTAMP,
            last_refreshed_at      TIMESTAMP,
            last_refresh_state     VARCHAR(30),
            last_refresh_error     TEXT,
            created_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_course_intake UNIQUE (course_id, intake_month, intake_year)
        )
        """)
    op.execute("CREATE INDEX ix_course_intake_course ON course_intake (course_id)")
    op.execute(
        "CREATE INDEX ix_course_intake_pdf ON course_intake (pushed_pdf_source_id) "
        "WHERE pushed_pdf_source_id IS NOT NULL"
    )

    op.execute("""
        CREATE TABLE course_source (
            id               SERIAL PRIMARY KEY,
            course_id        INTEGER NOT NULL REFERENCES course(id) ON DELETE CASCADE,
            intake_id        INTEGER REFERENCES course_intake(id) ON DELETE CASCADE,
            url              TEXT NOT NULL,
            normalized_url   TEXT NOT NULL,
            role             VARCHAR(30) NOT NULL DEFAULT 'course_page',
            state            VARCHAR(20) NOT NULL DEFAULT 'ok'
                CHECK (state IN ('ok', 'thin', 'pasted', 'gone')),
            content_hash     VARCHAR(64),
            pasted_text      TEXT,
            pasted_at        TIMESTAMP,
            last_fetch_error TEXT,
            first_seen_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_seen_at     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_course_source UNIQUE (course_id, normalized_url)
        )
        """)
    op.execute("CREATE INDEX ix_course_source_course ON course_source (course_id)")

    op.execute("""
        CREATE TABLE course_intake_history (
            id          SERIAL PRIMARY KEY,
            intake_id   INTEGER NOT NULL REFERENCES course_intake(id) ON DELETE CASCADE,
            changed_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            source      VARCHAR(20) NOT NULL,
            actor       VARCHAR(100),
            diff        JSONB NOT NULL
        )
        """)
    op.execute(
        "CREATE INDEX ix_course_intake_history_intake "
        "ON course_intake_history (intake_id, changed_at DESC)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS course_intake_history")
    op.execute("DROP TABLE IF EXISTS course_source")
    op.execute("DROP TABLE IF EXISTS course_intake")
    op.execute("DROP TABLE IF EXISTS course")
