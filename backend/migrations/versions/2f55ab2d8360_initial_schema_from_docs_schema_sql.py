"""initial schema from docs/schema.sql

Revision ID: 2f55ab2d8360
Revises:
Create Date: 2026-07-14 17:49:10.306416

Verbatim snapshot of docs/schema.sql (the source of truth) at the time this
migration was created. Schema changes go in docs/schema.sql plus a new delta
migration — never edit this file.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "2f55ab2d8360"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA_SQL = """
-- ─────────────────────────────────────────────
-- University core record
-- ─────────────────────────────────────────────
CREATE TABLE university_metadata (
    master_university_id                    VARCHAR(50) PRIMARY KEY,
    university_name                         VARCHAR(255) NOT NULL,
    min_ielts_required                      FLOAT DEFAULT 99.0,
    min_pte_required                        INT DEFAULT 99,
    min_ielts_equivalent_required           INT DEFAULT 99,
    min_cgpa_required                       FLOAT DEFAULT 4.0,
    moi_allowed                             BOOLEAN DEFAULT FALSE,
    ielts_equivalent_allowed                BOOLEAN DEFAULT FALSE,
    average_tuition_fee_annual_gbp          INT DEFAULT NULL,
    average_living_cost_annual_gbp          INT DEFAULT NULL,
    scholarship_available                   BOOLEAN DEFAULT FALSE,
    max_study_gap_years                     INT DEFAULT 0,
    available_intakes                       TEXT[],
    available_degrees                       TEXT[],
    last_updated                            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Website links approved for scraping
-- ─────────────────────────────────────────────
CREATE TABLE university_whitelist_urls (
    id                    SERIAL PRIMARY KEY,
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    url                   TEXT NOT NULL,
    normalized_url        TEXT NOT NULL,   -- lowercase, no trailing slash
    status                VARCHAR(20) DEFAULT 'active',  -- active | removed
    added_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- PDFs uploaded as an alternative to scraping
-- ─────────────────────────────────────────────
CREATE TABLE university_pdf_sources (
    pdf_id                VARCHAR(50) PRIMARY KEY,
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    original_filename     TEXT NOT NULL,
    storage_path          TEXT NOT NULL,   -- local:// in dev, spaces:// in prod
    status                VARCHAR(20) DEFAULT 'active',  -- active | removed
    uploaded_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Chunks — source-agnostic (URL or PDF)
-- ─────────────────────────────────────────────
CREATE TABLE university_chunks (
    chunk_id              SERIAL PRIMARY KEY,   -- reused directly as the Pinecone vector id
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    source_type           VARCHAR(10) NOT NULL DEFAULT 'url',  -- url | pdf
    source_url            TEXT,                  -- null if source_type = pdf
    pdf_id                VARCHAR(50) REFERENCES university_pdf_sources(pdf_id),  -- null if source_type = url
    data_type             VARCHAR(100),           -- tuition_fees | admission_criteria | accommodation | ...
    raw_chunked_data      TEXT NOT NULL,
    status                VARCHAR(20) DEFAULT 'staging',  -- staging | scraped | flagged
    pinecone_status       VARCHAR(20) DEFAULT 'synced',   -- synced | orphaned
    created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Alumni success records
-- ─────────────────────────────────────────────
CREATE TABLE alumni_profiles (
    alumni_id                    VARCHAR(50) PRIMARY KEY,
    master_university_id         VARCHAR(50) REFERENCES university_metadata(master_university_id),
    enrolled_course               VARCHAR(255) NOT NULL,
    intake                        VARCHAR(50) NOT NULL,
    degree_level                  VARCHAR(50) NOT NULL,
    alumni_previous_major         VARCHAR(255) NOT NULL,
    alumni_cgpa                   FLOAT NOT NULL,
    alumni_ielts_score            FLOAT DEFAULT NULL,
    alumni_moi_accepted           BOOLEAN DEFAULT FALSE,
    alumni_work_experience_years  INT DEFAULT 0,
    alumni_publications_count     INT DEFAULT 0,
    alumni_study_gap_years        INT DEFAULT 0,
    alumni_tuition_budget_paid    INT NOT NULL,
    alumni_got_scholarship        BOOLEAN DEFAULT FALSE,
    alumni_scholarship_amount     INT DEFAULT 0,
    alumni_original_pref_countries TEXT[],
    alumni_visa_rejection_history  TEXT[],
    raw_success_story_text         TEXT NOT NULL,   -- AI-written, anonymized
    status                         VARCHAR(20) DEFAULT 'active',  -- active | flagged
    created_at                     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


def upgrade() -> None:
    # asyncpg can't run multiple commands in one prepared statement
    for statement in SCHEMA_SQL.split(";"):
        if statement.strip():
            op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS alumni_profiles")
    op.execute("DROP TABLE IF EXISTS university_chunks")
    op.execute("DROP TABLE IF EXISTS university_pdf_sources")
    op.execute("DROP TABLE IF EXISTS university_whitelist_urls")
    op.execute("DROP TABLE IF EXISTS university_metadata")
