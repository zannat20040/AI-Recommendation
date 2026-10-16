"""snapshot requirement fields on approved recommendations

Revision ID: 73ac78fc1af9
Revises: f85e931e6b05
Create Date: 2026-10-16 16:02:43.852691

Real request: a counsellor's approved recommendation is precedent the
3rd matching tier (app/services/approved_corpus.py) serves to future
students -- but a university's own requirement fields can change later
(scrape+cutover, or a manual admin edit), silently leaving the approval
based on numbers that no longer apply. university_metadata.last_updated
can't answer "did a REQUIREMENT field change" -- it's touched by ANY
field write (apply_url, scholarship flags, etc per that column's own
comment), so comparing against it alone would false-positive constantly.

These 4 columns snapshot the exact requirement values live at approval
time; app.services.approved_corpus.orphan_stale_approved_recommendations
compares them against the CURRENT university_metadata row whenever a
requirement field is actually written (hooked into cutover's auto-apply,
the manual Fact-check accept/edit path, and the manual admin PATCH), and
auto-orphans (soft-flag, same pinecone_status='orphaned' mechanism
already used for a manually-flagged source response -- never a hard
delete, restorable via a fresh approval) any row whose snapshot no
longer matches.

Existing rows are backfilled from university_metadata's CURRENT values
(no historical record of what was true at their real approval time
exists) -- this is a deliberate "not stale yet" baseline, not a guess at
history: it means an old approval starts this feature from a clean
slate rather than everything already-approved suddenly being flagged
the moment this migration runs.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "73ac78fc1af9"
down_revision: str | None = "f85e931e6b05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE approved_recommendations
        ADD COLUMN min_cgpa_required_at_approval FLOAT,
        ADD COLUMN min_ielts_required_at_approval FLOAT,
        ADD COLUMN min_pte_required_at_approval INT,
        ADD COLUMN min_ielts_equivalent_required_at_approval INT
        """)
    op.execute("""
        UPDATE approved_recommendations ar
        SET min_cgpa_required_at_approval = um.min_cgpa_required,
            min_ielts_required_at_approval = um.min_ielts_required,
            min_pte_required_at_approval = um.min_pte_required,
            min_ielts_equivalent_required_at_approval = um.min_ielts_equivalent_required
        FROM university_metadata um
        WHERE um.master_university_id = ar.master_university_id
        """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE approved_recommendations
        DROP COLUMN min_cgpa_required_at_approval,
        DROP COLUMN min_ielts_required_at_approval,
        DROP COLUMN min_pte_required_at_approval,
        DROP COLUMN min_ielts_equivalent_required_at_approval
        """)
