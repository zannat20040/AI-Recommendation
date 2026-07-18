"""add alumni_english_requirement_waived to alumni_profiles

Revision ID: 7f4c2b9e6a83
Revises: 5e91c3a7f204
Create Date: 2026-07-18 11:00:00.000000

A THIRD, independent way the English-proficiency requirement can be
satisfied, alongside alumni_ielts_score and alumni_moi_accepted — NOT a
rename or replacement of either. alumni_moi_accepted means a specific
Medium-of-Instruction letter was submitted and accepted; this field means
the requirement was waived some other way (e.g. because of the applicant's
country/institution of prior education), independent of whether an MOI
letter exists. See app/services/alumni_extraction.py's field description
and the EXTRACTION_SYSTEM_PROMPT/MERGE_SYSTEM_PROMPT rules that
distinguish the two explicitly, so the extraction and merge LLM calls
never conflate them.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "7f4c2b9e6a83"
down_revision: str | None = "5e91c3a7f204"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE alumni_profiles ADD COLUMN alumni_english_requirement_waived "
        "BOOLEAN DEFAULT FALSE"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE alumni_profiles DROP COLUMN IF EXISTS alumni_english_requirement_waived"
    )
