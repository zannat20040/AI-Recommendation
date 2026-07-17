"""group alumni_staging into batches; add alumni_previous_degree_level

Revision ID: a3f68c1e9d52
Revises: d7c25a9e4f83
Create Date: 2026-07-17 12:00:00.000000

Sprint 5 redesign: files scattered across multiple documents for one real
student must merge into ONE reviewed profile, not one review per file.
- alumni_batches is new: review_status/confirmed_profile/alumni_id move here
  from alumni_staging, since they're now batch-level, not per-file. A batch
  accepts more files at ANY review_status (including 'stored') via
  add_documents, which reopens it to 'pending_review' without clearing
  confirmed_profile/alumni_id, so a late document amends the existing
  alumni_profiles row instead of creating a duplicate.
- alumni_staging gains batch_id + doc_index (explicit document order for the
  merge's "first non-null value in document order" rule) and loses the
  columns that moved to alumni_batches; redacted_text/extracted_profile
  become nullable because a file can now fail before either exists
  (unsupported type, oversized, text-extraction failure) and STILL gets a
  row (extraction_error is the single non-null-means-failed signal).
- alumni_staging.filename_key_mismatch + alumni_batches.filename_key_hash:
  CRM filenames can embed a student's email; original_filename is now always
  redacted before storage (pii.redact_filename), and a hashed fingerprint of
  the first detected email flags a batch that mixes two students' files.
- alumni_profiles gains alumni_previous_degree_level (bachelors|masters|phd),
  mirroring OutcomeRequest.degree_level's vocabulary but describing the
  APPLICANT'S PREVIOUS degree, never the outcome program.
- Pre-existing alumni_staging rows (if any) are backfilled into their own
  singleton batch, preserving the one-file-one-review semantics they were
  created under.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a3f68c1e9d52"
down_revision: str | None = "d7c25a9e4f83"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE alumni_batches (
            batch_id            VARCHAR(50) PRIMARY KEY,
            review_status       VARCHAR(20) DEFAULT 'pending_review',
            confirmed_profile   JSONB,
            filename_key_hash    VARCHAR(64),
            alumni_id           VARCHAR(50) REFERENCES alumni_profiles(alumni_id),
            created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            reviewed_at         TIMESTAMP,
            stored_at           TIMESTAMP
        )
        """)
    op.execute(
        "ALTER TABLE alumni_staging ADD COLUMN batch_id VARCHAR(50) "
        "REFERENCES alumni_batches(batch_id) ON DELETE CASCADE"
    )
    op.execute("ALTER TABLE alumni_staging ADD COLUMN doc_index INT NOT NULL DEFAULT 0")
    op.execute(
        "ALTER TABLE alumni_staging ADD COLUMN filename_key_mismatch BOOLEAN "
        "NOT NULL DEFAULT FALSE"
    )

    # backfill: every pre-existing row becomes its own singleton batch,
    # carrying over the review state it already had. No-op if the table is
    # empty (no production data at this stage of the project).
    op.execute("""
        INSERT INTO alumni_batches (batch_id, review_status, confirmed_profile,
                                     alumni_id, created_at, reviewed_at, stored_at)
        SELECT 'bat-' || substr(md5(upload_id), 1, 12), review_status, confirmed_profile,
               alumni_id, created_at, reviewed_at, stored_at
        FROM alumni_staging
        """)
    op.execute("""
        UPDATE alumni_staging
        SET batch_id = 'bat-' || substr(md5(upload_id), 1, 12)
        WHERE batch_id IS NULL
        """)

    op.execute("ALTER TABLE alumni_staging ALTER COLUMN batch_id SET NOT NULL")
    op.execute("ALTER TABLE alumni_staging DROP COLUMN confirmed_profile")
    op.execute("ALTER TABLE alumni_staging DROP COLUMN review_status")
    op.execute("ALTER TABLE alumni_staging DROP COLUMN alumni_id")
    op.execute("ALTER TABLE alumni_staging DROP COLUMN reviewed_at")
    op.execute("ALTER TABLE alumni_staging DROP COLUMN stored_at")
    op.execute("ALTER TABLE alumni_staging ALTER COLUMN redacted_text DROP NOT NULL")
    op.execute("ALTER TABLE alumni_staging ALTER COLUMN extracted_profile DROP NOT NULL")

    op.execute(
        "ALTER TABLE alumni_profiles ADD COLUMN alumni_previous_degree_level VARCHAR(20) "
        "DEFAULT NULL"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE alumni_profiles DROP COLUMN IF EXISTS alumni_previous_degree_level")

    op.execute("ALTER TABLE alumni_staging ADD COLUMN IF NOT EXISTS confirmed_profile JSONB")
    op.execute(
        "ALTER TABLE alumni_staging ADD COLUMN IF NOT EXISTS review_status VARCHAR(20) "
        "DEFAULT 'pending_review'"
    )
    op.execute(
        "ALTER TABLE alumni_staging ADD COLUMN IF NOT EXISTS alumni_id VARCHAR(50) "
        "REFERENCES alumni_profiles(alumni_id)"
    )
    op.execute("ALTER TABLE alumni_staging ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMP")
    op.execute("ALTER TABLE alumni_staging ADD COLUMN IF NOT EXISTS stored_at TIMESTAMP")
    # lossy for any batch with more than one document: every member row gets
    # the SAME confirmed_profile/alumni_id, collapsing "which document said
    # what" provenance. Acceptable for a dev-stage rollback path.
    op.execute("""
        UPDATE alumni_staging s
        SET confirmed_profile = b.confirmed_profile, review_status = b.review_status,
            alumni_id = b.alumni_id, reviewed_at = b.reviewed_at, stored_at = b.stored_at
        FROM alumni_batches b
        WHERE b.batch_id = s.batch_id
        """)
    # best-effort NOT NULL restore; documents that failed under the new model
    # never had these values, so backfill an empty placeholder
    op.execute("UPDATE alumni_staging SET redacted_text = '' WHERE redacted_text IS NULL")
    op.execute(
        "UPDATE alumni_staging SET extracted_profile = '{}'::JSONB "
        "WHERE extracted_profile IS NULL"
    )
    op.execute("ALTER TABLE alumni_staging ALTER COLUMN redacted_text SET NOT NULL")
    op.execute("ALTER TABLE alumni_staging ALTER COLUMN extracted_profile SET NOT NULL")
    op.execute("ALTER TABLE alumni_staging DROP COLUMN IF EXISTS batch_id")
    op.execute("ALTER TABLE alumni_staging DROP COLUMN IF EXISTS doc_index")
    op.execute("ALTER TABLE alumni_staging DROP COLUMN IF EXISTS filename_key_mismatch")
    op.execute("DROP TABLE IF EXISTS alumni_batches")
