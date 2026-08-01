"""add country to university_metadata

Revision ID: 6acc0531755d
Revises: 9d3e6a1c4f77
Create Date: 2026-07-18 15:00:00.000000

Nullable — new universities added via the manual create form or the
scrape delta-check flow do not populate this yet (that's a separate,
unimplemented decision tracked outside this migration, not documented here).
The 4 existing rows are backfilled manually after this migration runs,
not by a data statement here: only uni-live-greenwich is a real
university (Greenwich, London -> "United Kingdom"); the other three
(uni-3a71e25314df, uni-e2e-demo, uni-greenfield-demo) are test/demo data
with no real-world country and are left NULL.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "6acc0531755d"
down_revision: str | None = "9d3e6a1c4f77"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_metadata ADD COLUMN country VARCHAR(100)")


def downgrade() -> None:
    op.execute("ALTER TABLE university_metadata DROP COLUMN IF EXISTS country")
