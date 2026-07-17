"""alumni merge redesign: drop budget, gap years -> completion year, persisted merge

Revision ID: 5e91c3a7f204
Revises: 1abbac78c028
Create Date: 2026-07-18 09:00:00.000000

Part of the alumni review pipeline redesign (pass 3 becomes an AI-driven,
document-authority-aware merge, persisted once instead of recomputed on
every read — see app/services/alumni_merge.py):

- alumni_tuition_budget_paid dropped entirely (alumni_profiles,
  ExtractedAlumniProfile, extraction prompt, review form). Confirmed 0 rows
  in alumni_profiles before this migration was written, so no data loss.
  NOTE: docs/roadmap.md's Stage 2 matching-engine plan names this field as a
  budget-bracketing hard-filter input — removed anyway per explicit
  instruction; the roadmap doc is stale on this point until reconciled.
- alumni_study_gap_years renamed to alumni_previous_degree_completion_year:
  no longer a computed gap, just the YEAR (never a fabricated month/day)
  the previous degree was completed, as stated in a document. DEFAULT 0
  dropped — 0 was a meaningless sentinel for "not stated" on a gap-years
  count; for a year value "not stated" must be NULL.
- alumni_batches gains ai_merged_profile (JSONB) and ai_merge_error (TEXT):
  the persisted pass-3 merge result (chosen values + per-field source
  document(s) + conflicting flags) and, when the merge call itself failed,
  why — so the batch still appears in review with a visible error and a
  retry action (POST /alumni/{batch_id}/remerge) instead of losing the
  whole bulk_upload/add_documents call over a transient LLM problem.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "5e91c3a7f204"
down_revision: str | None = "1abbac78c028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN alumni_tuition_budget_paid")
    op.execute(
        "ALTER TABLE alumni_profiles RENAME COLUMN alumni_study_gap_years "
        "TO alumni_previous_degree_completion_year"
    )
    op.execute(
        "ALTER TABLE alumni_profiles ALTER COLUMN alumni_previous_degree_completion_year "
        "DROP DEFAULT"
    )
    op.execute("ALTER TABLE alumni_batches ADD COLUMN ai_merged_profile JSONB")
    op.execute("ALTER TABLE alumni_batches ADD COLUMN ai_merge_error TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE alumni_batches DROP COLUMN IF EXISTS ai_merge_error")
    op.execute("ALTER TABLE alumni_batches DROP COLUMN IF EXISTS ai_merged_profile")
    op.execute(
        "ALTER TABLE alumni_profiles ALTER COLUMN alumni_previous_degree_completion_year "
        "SET DEFAULT 0"
    )
    op.execute(
        "ALTER TABLE alumni_profiles RENAME COLUMN alumni_previous_degree_completion_year "
        "TO alumni_study_gap_years"
    )
    # re-added as NOT NULL (matching the original schema) via a temporary
    # default so this succeeds even if rows exist by the time this runs;
    # the default is then dropped to match the original column exactly.
    op.execute(
        "ALTER TABLE alumni_profiles ADD COLUMN alumni_tuition_budget_paid "
        "INT NOT NULL DEFAULT 0"
    )
    op.execute("ALTER TABLE alumni_profiles ALTER COLUMN alumni_tuition_budget_paid DROP DEFAULT")
