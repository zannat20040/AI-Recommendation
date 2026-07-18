"""add alumni_nationality and alumni_current_residence_country

Revision ID: c1a7d94f0b52
Revises: 7f4c2b9e6a83
Create Date: 2026-07-18 12:00:00.000000

Two new independent, geography-related facts about the applicant, distinct
from each other and from the existing alumni_original_pref_countries
(where they wanted to STUDY, a preference, not a fact about where they are
or are from):

- alumni_nationality: country of origin / passport nationality.
- alumni_current_residence_country: the country the applicant physically
  lives in right now (visa documents, CV address, employment letters).

A person's nationality, current residence, and study preference are
commonly three different countries. See
app/services/alumni_extraction.py's EXTRACTION_SYSTEM_PROMPT and
app/services/alumni_merge.py's MERGE_SYSTEM_PROMPT for the explicit rules
that keep the extraction/merge LLM calls from conflating them.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c1a7d94f0b52"
down_revision: str | None = "7f4c2b9e6a83"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE alumni_profiles ADD COLUMN alumni_nationality VARCHAR(100)")
    op.execute(
        "ALTER TABLE alumni_profiles ADD COLUMN alumni_current_residence_country VARCHAR(100)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN IF EXISTS alumni_current_residence_country")
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN IF EXISTS alumni_nationality")
