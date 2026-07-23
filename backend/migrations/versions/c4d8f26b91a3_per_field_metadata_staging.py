"""split university_metadata_staging into one row per field, add superseded_at

Revision ID: c4d8f26b91a3
Revises: f8c30b6a1e92
Create Date: 2026-07-23 12:00:00.000000

Moves university_metadata_staging from "one row bundles N fields in a single
proposed_changes JSONB blob, one row-level applied_at" to "one row per field,
each with its own applied_at" -- the schema change behind per-field partial
cutover apply (conflicting fields held back individually instead of one bad
field aborting the whole staged delta, chunk promotion included).

field_name is nullable: a delta-check run that failed before extracting
anything (error IS NOT NULL, proposed_changes was always '{}') has no field to
attach to and keeps that shape unchanged -- it was already effectively "no
field" before this migration, so it needs no splitting, just the two new
columns. Same for a review that rejected every field (empty {}, no error):
nothing to act on, left as a field_name-IS-NULL historical marker. Verified
against the live dev DB before writing this: zero rows have error IS NOT NULL
AND proposed_changes != '{}' (this DB has never recorded a failed delta-check
run at all), so there is nothing that would be mis-split by that shape check.

superseded_at marks a field-row no-longer-actionable without deleting it,
following the existing university_chunks.superseded_at convention (schema.sql)
-- non-NULL means a newer proposal or a manual edit pre-empted this one.

Backfill (upgrade), in three steps:
1. Split every pre-existing row with 1+ real field keys in proposed_changes
   into one new row per field, each carrying that row's own
   model_used/error/applied_at/created_at unchanged -- no history lost, just
   unbundled. Keyed on field_name IS NULL (true for every row before this
   migration runs, since the column is brand new) so the newly-inserted
   per-field rows -- which always set field_name -- can never be mistaken for
   original rows needing a split.
2. Delete the original bundled rows the split just replaced (same field_name
   IS NULL key -- the split's own output is immune to this DELETE since it
   always sets field_name).
3. Dedupe across this DB's FULL HISTORY, not just one review chain: two
   DIFFERENT bundled rows (e.g. an original scrape delta and a later
   re-scrape's delta, computed independently, possibly weeks apart) can each
   have proposed the same field while neither was ever applied. After step 1
   splits both, that field would have multiple simultaneously-pending
   per-field rows -- something the going-forward code never produces
   (store_staged_delta/update_requirements/resolve_pending_field all
   supersede a field's prior pending row before creating a new one) and which
   would show the admin confusing duplicate/stale proposals for one field.
   Confirmed present in the live dev DB before writing this step: 6 distinct
   (university, field) pairs across uni-c801a8f0db30 and uni-live-greenwich,
   up to 8 simultaneously-pending rows for a single field. Step 3 applies the
   same "newest wins" rule as the going-forward code, once, as a backfill:
   per (master_university_id, field_name) group of still-unapplied rows,
   only the highest id survives as pending; the rest are superseded with the
   same migration-transaction timestamp.

Downgrade: re-bundles per-field rows sharing the same
(master_university_id, model_used, error, applied_at, created_at) back into
one row via jsonb_object_agg. This is a best-effort, lossy reversal for any
row created after adopting the per-field model (accepted per this repo's
existing convention for narrowing/lossy downgrades, see a7e21d9c4f60):
superseded_at itself is dropped with no equivalent in the old shape (so step
3's backfill supersessions are silently undone -- the downgraded row looks
exactly like the original pre-migration bundled row, duplicates and all,
which is correct: that IS what it originally was), and two unrelated
field-rows that coincidentally share the exact same timestamp/model_used/
error would incorrectly merge -- astronomically unlikely in practice
(CURRENT_TIMESTAMP is transaction-scoped, so only fields written in the SAME
transaction share a value), not attempted to be guarded against.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c4d8f26b91a3"
down_revision: str | None = "f8c30b6a1e92"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE university_metadata_staging ADD COLUMN field_name VARCHAR(100)")
    op.execute("ALTER TABLE university_metadata_staging ADD COLUMN superseded_at TIMESTAMP")

    op.execute("""
        INSERT INTO university_metadata_staging
            (master_university_id, field_name, proposed_changes, model_used,
             error, applied_at, created_at)
        SELECT s.master_university_id, kv.key, kv.value, s.model_used,
               s.error, s.applied_at, s.created_at
        FROM university_metadata_staging s,
             LATERAL jsonb_each(s.proposed_changes) AS kv(key, value)
        WHERE s.field_name IS NULL AND s.proposed_changes != '{}'::jsonb
        """)
    op.execute("""
        DELETE FROM university_metadata_staging
        WHERE field_name IS NULL AND proposed_changes != '{}'::jsonb
        """)

    # Backfill dedupe across full history -- see module docstring step 3.
    op.execute("""
        WITH ranked AS (
            SELECT id, ROW_NUMBER() OVER (
                PARTITION BY master_university_id, field_name ORDER BY id DESC
            ) AS rn
            FROM university_metadata_staging
            WHERE field_name IS NOT NULL AND applied_at IS NULL AND superseded_at IS NULL
        )
        UPDATE university_metadata_staging s
        SET superseded_at = CURRENT_TIMESTAMP
        FROM ranked r
        WHERE s.id = r.id AND r.rn > 1
        """)


def downgrade() -> None:
    op.execute("""
        WITH merged AS (
            SELECT master_university_id, model_used, error, applied_at, created_at,
                   jsonb_object_agg(field_name, proposed_changes) AS bundled
            FROM university_metadata_staging
            WHERE field_name IS NOT NULL
            GROUP BY master_university_id, model_used, error, applied_at, created_at
        )
        INSERT INTO university_metadata_staging
            (master_university_id, proposed_changes, model_used, error, applied_at, created_at)
        SELECT master_university_id, bundled, model_used, error, applied_at, created_at
        FROM merged
        """)
    op.execute("DELETE FROM university_metadata_staging WHERE field_name IS NOT NULL")
    op.execute("ALTER TABLE university_metadata_staging DROP COLUMN field_name")
    op.execute("ALTER TABLE university_metadata_staging DROP COLUMN superseded_at")
