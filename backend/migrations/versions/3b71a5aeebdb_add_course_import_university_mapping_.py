"""add course import university mapping table

Revision ID: 3b71a5aeebdb
Revises: fe1a42d9531f
Create Date: 2026-09-16 22:35:37.775619

Persistent replacement for the (source_university, source_campus) ->
master_university_id decisions that used to live only in a 24h-TTL Redis
key per one-off import session (app/services/course_entry_import.py). A
manual mapping decision needs to survive forever, independent of any one
session, so a repeat CSV import or a future CRM sync never re-asks an
admin a question they already answered -- this table is the single source
of truth for that, not Redis.

source_key is the same "{university}||{campus}" string
group_key()/dedup_key() already use elsewhere in this feature -- not a new
identity scheme, just persisted instead of ephemeral.

master_university_id ON DELETE SET NULL (not CASCADE): if the mapped
university is ever deleted, the mapping row survives as "unmapped again"
(same shape as never having been mapped) rather than silently vanishing
and losing the fact that this source group needs a human decision at all.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "3b71a5aeebdb"
down_revision: str | None = "fe1a42d9531f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE course_import_university_mapping (
            source_key            TEXT PRIMARY KEY,
            master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE SET NULL,
            university_name       TEXT,
            skipped                BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS course_import_university_mapping")
