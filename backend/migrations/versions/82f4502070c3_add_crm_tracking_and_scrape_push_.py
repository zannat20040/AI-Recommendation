"""add crm tracking and scrape push columns to course entries

Revision ID: 82f4502070c3
Revises: 3b71a5aeebdb
Create Date: 2026-09-16 22:35:39.068644

Two independent-but-related extensions to university_pdf_course_entries,
both needed for the CRM-sync pipeline (docs/roadmap.md, CRM course-sync
planning):

1. source / crm_last_seen_at / pending_removal -- distinguishes a row a
   bulk import (CSV backfill or future CRM sync) created from one the data
   team hand-built via the one-at-a-time CourseEntryForm. Only 'crm' rows
   are ever eligible for the removal-detection flow (a sync no longer
   listing a course flags it here for a human to confirm/dismiss --
   NEVER auto-deleted); a 'manual' row is permanently outside that flow,
   full stop, regardless of what any future sync sees or doesn't see.
   crm_last_seen_at is only meaningful when source='crm'.

2. pushed_pdf_source_id / pushed_at -- tracks the CURRENT active
   university_pdf_sources row (if any) this course's generated PDF was
   last pushed into for the scrape/chunk/Pinecone pipeline. Lets a re-push
   auto-supersede the exact right old source (via the existing
   flag_pdf_removed cascade) instead of a human having to hunt it down, or
   worse, leaving it live and creating a duplicate.

pushed_pdf_source_id ON DELETE SET NULL: if that pdf_source row is ever
hard-deleted some other way, this just reads as "never pushed" again
rather than a dangling reference.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "82f4502070c3"
down_revision: str | None = "3b71a5aeebdb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE university_pdf_course_entries
            ADD COLUMN source                VARCHAR(20) NOT NULL DEFAULT 'manual',
            ADD COLUMN crm_last_seen_at       TIMESTAMP,
            ADD COLUMN pending_removal        BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN pushed_pdf_source_id   VARCHAR(50) REFERENCES university_pdf_sources(pdf_id) ON DELETE SET NULL,
            ADD COLUMN pushed_at              TIMESTAMP
        """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE university_pdf_course_entries
            DROP COLUMN IF EXISTS source,
            DROP COLUMN IF EXISTS crm_last_seen_at,
            DROP COLUMN IF EXISTS pending_removal,
            DROP COLUMN IF EXISTS pushed_pdf_source_id,
            DROP COLUMN IF EXISTS pushed_at
        """)
