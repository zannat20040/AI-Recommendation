"""add priority to student_submissions

Revision ID: e4f7a29c831d
Revises: 9f2a6e1d4b57
Create Date: 2026-08-01 10:00:00.000000

Admin lead-triage field (2026-08-01): "high"/"low", set from a new mandatory
yes/no question at the end of both widget flows ("Would you like a
counsellor to reach out to you directly?") -- distinct from the existing
student_submission_contacts.consent_to_contact, which is an optional,
upload-flow-only opt-in checkbox and has no bearing on this field. Lives on
student_submissions (the academic/preference table, alongside
scholarship_required) rather than the contacts table, since this is a
mandatory-in-both-flows StudentProfilePayload field, not a PII/consent
concept. No server-side default -- every real submission going forward sets
it explicitly; existing rows get NULL, which the admin /leads page treats as
"low" for display (never re-interpreted as a real "high").
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e4f7a29c831d"
down_revision: str | None = "9f2a6e1d4b57"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE student_submissions ADD COLUMN priority VARCHAR(10)")


def downgrade() -> None:
    op.execute("ALTER TABLE student_submissions DROP COLUMN IF EXISTS priority")
