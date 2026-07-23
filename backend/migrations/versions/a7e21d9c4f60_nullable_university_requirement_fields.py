"""make university_metadata requirement fields nullable, backfill unconfirmed cells to NULL

Revision ID: a7e21d9c4f60
Revises: d69e8e2c483a
Create Date: 2026-07-22 15:00:00.000000

min_ielts_required/min_pte_required/min_ielts_equivalent_required/
min_cgpa_required previously defaulted to 99.0/99/99/4.0 -- an undocumented
sentinel meaning "never confirmed by a scrape," indistinguishable in the
schema from a genuine value. UniversityCreate's app-level default changes
to None alongside this migration (matching average_tuition_fee_annual_gbp's
existing nullable pattern); this drops the DB-level default and backfills
every existing cell to NULL unless it was actually set by an applied delta
review -- the only real write path to these columns.

Driven by delta history, not by comparing against the sentinel constant:
uni-live-greenwich's min_ielts_required held 6.0 (not the sentinel) but has
zero applied *or* pending deltas ever mentioning that field -- it was typed
directly into a creation request, never confirmed by real scraped/PDF
content, so it is nulled here too. Both universities whose
min_cgpa_required=2.8 IS backed by an applied delta (uni-e2e-demo,
uni-live-greenwich) are left untouched. Verified against the live dev DB
before writing this migration: 26 of 28 (field, university) cells null out,
exactly these 2 cells survive.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a7e21d9c4f60"
down_revision: str | None = "d69e8e2c483a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULTS = {
    "min_ielts_required": "99.0",
    "min_pte_required": "99",
    "min_ielts_equivalent_required": "99",
    "min_cgpa_required": "4.0",
}


def upgrade() -> None:
    for field in _DEFAULTS:
        op.execute(f"ALTER TABLE university_metadata ALTER COLUMN {field} DROP DEFAULT")
        op.execute(
            f"""
            UPDATE university_metadata
            SET {field} = NULL
            WHERE NOT EXISTS (
                SELECT 1 FROM university_metadata_staging s
                WHERE s.master_university_id = university_metadata.master_university_id
                  AND s.applied_at IS NOT NULL
                  AND jsonb_exists(s.proposed_changes, '{field}')
            )
            """
        )


def downgrade() -> None:
    # Backfilling NULL back to the sentinel is lossy for any cell whose
    # never-confirmed value wasn't literally the sentinel (uni-live-greenwich's
    # prior min_ielts_required=6.0 comes back as 99.0, not 6.0) -- accepted
    # per this repo's existing convention for narrowing/lossy downgrades (see
    # 9d3e6a1c4f77's alumni_previous_major/alumni_cgpa sentinel backfill).
    for field, default in _DEFAULTS.items():
        op.execute(f"UPDATE university_metadata SET {field} = {default} WHERE {field} IS NULL")
        op.execute(f"ALTER TABLE university_metadata ALTER COLUMN {field} SET DEFAULT {default}")
