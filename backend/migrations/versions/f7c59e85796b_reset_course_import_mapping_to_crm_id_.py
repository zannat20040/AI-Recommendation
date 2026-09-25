"""reset course import mapping to crm id keyed scheme

Revision ID: f7c59e85796b
Revises: 9fc5c57fc33c
Create Date: 2026-09-26

No schema change -- course_import_university_mapping's source_key column
is still just TEXT, but what goes IN it changes completely: it used to be
"{csv university name}||{csv campus}" (the one-off CSV-backfill era); from
now on it's the CRM's own numeric university.id (e.g. "264"), stringified.
The two key schemes are permanently incompatible with each other (a CRM id
was never a valid CSV name||campus string and vice versa), so the old rows
would just sit there forever as dead, unreachable data under the new
scheme -- explicit product decision (2026-09-26) to wipe them rather than
carry them along: the university.py CSV-upload path is retired too (real
CRM sync replaces it), so nothing will ever look them up again by the old
key shape, and re-mapping under the new id-keyed scheme is a five-minute
admin task, not a data-loss risk.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f7c59e85796b"
down_revision: str | None = "9fc5c57fc33c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("TRUNCATE TABLE course_import_university_mapping")


def downgrade() -> None:
    # The old rows are gone for good -- nothing to restore. A downgrade
    # just leaves the table empty, same as right after upgrade.
    pass
