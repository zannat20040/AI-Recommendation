"""widen alumni_previous_degree_level to free text

Revision ID: 43a6fb97508b
Revises: a3f68c1e9d52
Create Date: 2026-07-17 15:00:00.000000

alumni_previous_degree_level was a closed Literal["bachelors","masters","phd"]
at the application layer and VARCHAR(20) at the DB layer. Real documents
state other levels too (Diploma, Postgraduate Certificate, Associate
Degree, ...), so the extraction schema is now free text and the merge's
bundle-ranking logic (app/services/alumni_merge.py) ranks against a small
known-levels table, falling back to informational-only (never
auto-blocking) for anything it doesn't recognize. VARCHAR(20) would reject
a value like "Postgraduate Certificate" (24 chars) outright — widen to
VARCHAR(100), comfortably long for any real degree-level description.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "43a6fb97508b"
down_revision: str | None = "a3f68c1e9d52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE alumni_profiles ALTER COLUMN alumni_previous_degree_level TYPE VARCHAR(100)"
    )


def downgrade() -> None:
    # lossy: narrowing back to VARCHAR(20) would raise on any existing value
    # longer than that (e.g. "Postgraduate Certificate") -- truncate first so
    # the downgrade completes instead of failing partway through.
    op.execute(
        "UPDATE alumni_profiles SET alumni_previous_degree_level = "
        "left(alumni_previous_degree_level, 20) "
        "WHERE length(alumni_previous_degree_level) > 20"
    )
    op.execute(
        "ALTER TABLE alumni_profiles ALTER COLUMN alumni_previous_degree_level TYPE VARCHAR(20)"
    )
