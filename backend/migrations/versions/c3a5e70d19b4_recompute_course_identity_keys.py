"""recompute course.identity_key with the canonical identity rules

Revision ID: c3a5e70d19b4
Revises: b7d41c9e5a02
Create Date: 2026-12-05 21:00:00.000000

The identity key used to contain the free-text campus and study mode, so the AI
wording them differently on a re-run created a duplicate course. The key is now
built from canonical parts (see app.services.courses.build_identity_key) and
the campus is matched fuzzily at lookup time. Existing rows are recomputed.
Rows that now collide (real duplicates created before this change) are kept --
nothing is merged or deleted here -- but get a `|dup<id>` suffix so the unique
constraint holds; they are visible in the UI and can be removed by hand.
Data change only; downgrade restores the old four-part key.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from app.services.courses import (
    build_identity_key,
    campus_compatible,
    campus_tokens,
    normalize_text,
)

revision: str = "c3a5e70d19b4"
down_revision: str | None = "b7d41c9e5a02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        text(
            "SELECT id, master_university_id, course_name, degree_level, campus, study_mode "
            "FROM course ORDER BY id"
        )
    ).all()
    conn.execute(text("UPDATE course SET identity_key = 'tmp-' || id::text"))
    assigned: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for r in rows:
        base = build_identity_key(r.course_name, r.degree_level, r.campus, r.study_mode)
        bucket = assigned.setdefault((r.master_university_id, base), [])
        if any(campus_compatible(campus, r.campus) for campus, _ in bucket):
            key = f"{base}|dup{r.id}"
        elif not bucket:
            key = base
        else:
            key = f"{base}|{'-'.join(sorted(campus_tokens(r.campus))) or 'other'}"
        bucket.append((r.campus, key))
        conn.execute(
            text("UPDATE course SET identity_key = :k WHERE id = :id"), {"k": key, "id": r.id}
        )


def downgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        text("SELECT id, course_name, degree_level, campus, study_mode FROM course ORDER BY id")
    ).all()
    conn.execute(text("UPDATE course SET identity_key = 'tmp-' || id::text"))
    for r in rows:
        key = "|".join(
            normalize_text(p) for p in (r.course_name, r.degree_level, r.campus, r.study_mode)
        )
        conn.execute(
            text("UPDATE course SET identity_key = :k WHERE id = :id"),
            {"k": f"{key}|{r.id}", "id": r.id},
        )
