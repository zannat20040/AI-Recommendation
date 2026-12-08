"""add admin activity tracking tables

Revision ID: 4f718707f014
Revises: e92e51fc5133
Create Date: 2026-09-02 23:05:20.304847

Two new, standalone tables for the admin "Team Activity" feature --
neither touches any existing table/column.

admin_daily_activity: one row per (user, day). Active seconds accumulate
via a single atomic UPSERT per heartbeat (see app/services/activity.py) --
never one row per heartbeat/request, so this table's growth is bounded by
users x days, not request volume.

admin_action_log: one row per real write action (course entry
added/edited/deleted, PDF uploaded, etc) -- deliberately NOT page views
or read requests, so this stays small and high-signal. Survives deletion
of the thing it describes (e.g. a deleted course entry), since the log
row is independent of the entity's own lifecycle.

Real-time "who's online right now" and "what page are they on" are NOT
persisted anywhere -- that's a short-TTL Redis key only (see
app/services/activity.py), by design: it's ephemeral, auto-expiring
presence info, not history worth a durable row.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "4f718707f014"
down_revision: str | None = "e92e51fc5133"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE admin_daily_activity (
            user_id         VARCHAR(50) NOT NULL REFERENCES admin_users(user_id) ON DELETE CASCADE,
            activity_date   DATE NOT NULL,
            active_seconds  INTEGER NOT NULL DEFAULT 0,
            last_seen_at    TIMESTAMP NOT NULL,
            PRIMARY KEY (user_id, activity_date)
        )
        """)
    op.execute("""
        CREATE TABLE admin_action_log (
            id            SERIAL PRIMARY KEY,
            user_id       VARCHAR(50) NOT NULL REFERENCES admin_users(user_id) ON DELETE CASCADE,
            action        VARCHAR(50) NOT NULL,
            entity_type   VARCHAR(50),
            entity_id     TEXT,
            detail        TEXT,
            created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
    op.execute("""
        CREATE INDEX ix_admin_action_log_user_created ON admin_action_log (user_id, created_at)
        """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS admin_action_log")
    op.execute("DROP TABLE IF EXISTS admin_daily_activity")
