"""alumni english test type/score split, add preferred subjects/intakes

Revision ID: b7d4f19a6c53
Revises: c4d8f26b91a3
Create Date: 2026-07-27 15:00:00.000000

Two independent schema gaps fixed together (same table, same migration
mechanics):

- alumni_ielts_score (a single float, hardcoded to IELTS) is replaced by
  alumni_english_test_type + alumni_english_test_score -- a typed pair
  mirroring app/services/alumni_extraction.py's EnglishTestSchema exactly,
  so an alumnus who took PTE or TOEFL is no longer silently forced into an
  IELTS-shaped field. Every historical non-null alumni_ielts_score value is
  backfilled as test_type='ielts' -- this is a PURE shape migration, not a
  re-extraction: the old extractor only ever asked for an IELTS score, so
  every existing value already IS an IELTS score by construction, never an
  ambiguous "could have been PTE" case.
- alumni_preferred_subjects and alumni_preferred_intakes are new, following
  the EXACT same pattern as the existing alumni_original_pref_countries:
  bare TEXT[], no DB-level default (the Pydantic model's default_factory
  handles that at the application layer), merged deterministically by
  list-union rather than an AI judgment call (see
  app/services/alumni_merge.py's _LIST_UNION_FIELDS) since these are
  interest signals, not binding facts needing conflict resolution.

Downgrade caveat: reverting past this migration is LOSSY for any row whose
alumni_english_test_type isn't 'ielts' -- the old single-float shape has no
way to represent a PTE/TOEFL/other score, so that data is dropped on
downgrade. This is inherent to reverting past a genuine capability
expansion, not a migration bug (same shape as 5e91c3a7f204's budget-column
downgrade note).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b7d4f19a6c53"
down_revision: str | None = "c4d8f26b91a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE alumni_profiles ADD COLUMN alumni_english_test_type VARCHAR(20)")
    op.execute("ALTER TABLE alumni_profiles ADD COLUMN alumni_english_test_score FLOAT")
    op.execute(
        "UPDATE alumni_profiles SET alumni_english_test_type = 'ielts', "
        "alumni_english_test_score = alumni_ielts_score WHERE alumni_ielts_score IS NOT NULL"
    )
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN alumni_ielts_score")
    op.execute("ALTER TABLE alumni_profiles ADD COLUMN alumni_preferred_subjects TEXT[]")
    op.execute("ALTER TABLE alumni_profiles ADD COLUMN alumni_preferred_intakes TEXT[]")


def downgrade() -> None:
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN IF EXISTS alumni_preferred_intakes")
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN IF EXISTS alumni_preferred_subjects")
    op.execute("ALTER TABLE alumni_profiles ADD COLUMN alumni_ielts_score FLOAT")
    op.execute(
        "UPDATE alumni_profiles SET alumni_ielts_score = alumni_english_test_score "
        "WHERE alumni_english_test_type = 'ielts'"
    )
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN IF EXISTS alumni_english_test_score")
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN IF EXISTS alumni_english_test_type")
