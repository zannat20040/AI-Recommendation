"""course_intake: an intake can be a term (fall, winter, spring, summer) instead of a month

Revision ID: f1a6d3c8e2b4
Revises: e5c8a1f3b9d2
"""

from alembic import op

revision = "f1a6d3c8e2b4"
down_revision = "e5c8a1f3b9d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE course_intake ADD COLUMN intake_term VARCHAR(10)")
    op.execute("ALTER TABLE course_intake ALTER COLUMN intake_month DROP NOT NULL")
    op.execute(
        "ALTER TABLE course_intake ADD CONSTRAINT ck_course_intake_term "
        "CHECK (intake_term IN ('fall', 'winter', 'spring', 'summer'))"
    )
    op.execute(
        "ALTER TABLE course_intake ADD CONSTRAINT ck_course_intake_month_or_term "
        "CHECK (num_nonnulls(intake_month, intake_term) = 1)"
    )
    op.execute("ALTER TABLE course_intake DROP CONSTRAINT uq_course_intake")
    op.execute(
        "CREATE UNIQUE INDEX uq_course_intake ON course_intake "
        "(course_id, COALESCE(intake_month, 0), COALESCE(intake_term, ''), intake_year)"
    )


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM course_intake WHERE intake_term IS NOT NULL) THEN
                RAISE EXCEPTION 'term intakes exist: remove them by hand before downgrading';
            END IF;
        END $$
        """)
    op.execute("DROP INDEX uq_course_intake")
    op.execute(
        "ALTER TABLE course_intake ADD CONSTRAINT uq_course_intake "
        "UNIQUE (course_id, intake_month, intake_year)"
    )
    op.execute("ALTER TABLE course_intake DROP CONSTRAINT ck_course_intake_month_or_term")
    op.execute("ALTER TABLE course_intake DROP CONSTRAINT ck_course_intake_term")
    op.execute("ALTER TABLE course_intake ALTER COLUMN intake_month SET NOT NULL")
    op.execute("ALTER TABLE course_intake DROP COLUMN intake_term")
