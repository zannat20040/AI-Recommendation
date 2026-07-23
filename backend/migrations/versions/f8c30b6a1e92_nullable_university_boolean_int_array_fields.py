"""make moi_allowed/ielts_equivalent_allowed/scholarship_available/max_study_gap_years/available_intakes/available_degrees nullable

Revision ID: f8c30b6a1e92
Revises: a7e21d9c4f60
Create Date: 2026-07-22 18:00:00.000000

Same sentinel/provenance gap as a7e21d9c4f60, applied to five more
fields:

- moi_allowed/ielts_equivalent_allowed/scholarship_available
  (BOOLEAN DEFAULT FALSE) and max_study_gap_years (INT DEFAULT 0) are
  structurally identical to the four already fixed -- the extraction layer
  (ExtractedUniversityMetadata) was already null-first for all four, only
  the storage defaults masked it. Backfilled the same way: NULL unless an
  applied delta actually confirmed the field.

- available_intakes/available_degrees (TEXT[]) are a different case: they
  have no DB-level default at all (Postgres already defaults an
  unspecified TEXT[] column to NULL) -- the empty-list behavior was purely
  an application-layer artifact (UniversityCreate's now-removed
  Field(default_factory=list)). And unlike every other field here, no
  delta-check field extracts these two at all, so there is no "confirmed
  by an applied delta" signal to check against -- every existing empty
  array is backfilled to NULL unconditionally. This is a structural fix
  only: nothing today can populate a genuinely-confirmed value for either
  field. Verified against the live dev DB before writing this: all 7
  existing rows hold the empty-array default for both fields, so this
  affects no real data either way.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f8c30b6a1e92"
down_revision: str | None = "a7e21d9c4f60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULTS = {
    "moi_allowed": "FALSE",
    "ielts_equivalent_allowed": "FALSE",
    "scholarship_available": "FALSE",
    "max_study_gap_years": "0",
}

_ARRAY_FIELDS = ["available_intakes", "available_degrees"]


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
    for field in _ARRAY_FIELDS:
        op.execute(f"UPDATE university_metadata SET {field} = NULL WHERE {field} = '{{}}'")


def downgrade() -> None:
    # Same accepted lossy-downgrade convention as a7e21d9c4f60/9d3e6a1c4f77:
    # backfilling NULL back to the sentinel/empty-array cannot distinguish a
    # cell that was genuinely untouched from one nulled out despite a
    # non-sentinel value (none exist for these five fields in current data,
    # but the migration doesn't special-case that -- it wasn't needed here).
    for field in _ARRAY_FIELDS:
        op.execute(f"UPDATE university_metadata SET {field} = '{{}}' WHERE {field} IS NULL")
    for field, default in _DEFAULTS.items():
        op.execute(f"UPDATE university_metadata SET {field} = {default} WHERE {field} IS NULL")
        op.execute(f"ALTER TABLE university_metadata ALTER COLUMN {field} SET DEFAULT {default}")
