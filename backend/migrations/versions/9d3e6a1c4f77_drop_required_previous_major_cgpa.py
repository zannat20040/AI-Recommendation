"""drop NOT NULL on alumni_previous_major and alumni_cgpa

Revision ID: 9d3e6a1c4f77
Revises: c1a7d94f0b52
Create Date: 2026-07-18 14:00:00.000000

Removes the required-field restriction on the Review Modal entirely: a
confirmed profile is now saveable with ANY field left empty/null,
including alumni_previous_major and alumni_cgpa, the last two fields that
still had a required/non-null override on ConfirmedProfile
(app/services/alumni.py) and a NOT NULL constraint at the DB layer. Both
layers had to change together — dropping only the Pydantic-level
validation would have let a null-major/CGPA review pass the API, then
fail with a raw Postgres NOT NULL violation at outcome-mapping time
instead of actually being saveable.

0 rows in alumni_profiles at the time this was written, confirmed before
writing it — DROP NOT NULL itself is non-destructive regardless (it never
touches existing data), but noted for consistency with this repo's
practice of checking before schema changes that touch existing columns.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "9d3e6a1c4f77"
down_revision: str | None = "c1a7d94f0b52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE alumni_profiles ALTER COLUMN alumni_previous_major DROP NOT NULL")
    op.execute("ALTER TABLE alumni_profiles ALTER COLUMN alumni_cgpa DROP NOT NULL")


def downgrade() -> None:
    # re-adding NOT NULL would fail on any existing NULL row -- backfill a
    # sentinel first so the downgrade completes instead of failing partway
    # through, matching this repo's convention for lossy/narrowing downgrades.
    op.execute(
        "UPDATE alumni_profiles SET alumni_previous_major = '' "
        "WHERE alumni_previous_major IS NULL"
    )
    op.execute("UPDATE alumni_profiles SET alumni_cgpa = 0 WHERE alumni_cgpa IS NULL")
    op.execute("ALTER TABLE alumni_profiles ALTER COLUMN alumni_previous_major SET NOT NULL")
    op.execute("ALTER TABLE alumni_profiles ALTER COLUMN alumni_cgpa SET NOT NULL")
