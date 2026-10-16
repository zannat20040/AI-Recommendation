"""Smoke test: StagedBatch.alumnus_meets_current_requirements (app/services/
alumni.py's _check_alumnus_meets_current_requirements) against REAL
Postgres -- a stored alumnus's own stated CGPA/English score compared
LIVE, on every read, against the university's CURRENT requirement
minimums (reuses matching_filters.alumnus_meets_current_requirements
directly, the exact same function the live matching pipeline uses).

Seeds alumni_batches/alumni_profiles directly via SQL -- the full
bulk_upload/review/outcome pipeline isn't what's under test here, just
this one computed field on read.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services import alumni

pytestmark = pytest.mark.smoke


async def _seed_university(
    engine: AsyncEngine, university_id: str, min_cgpa_required: float | None
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata "
                "(master_university_id, university_name, min_cgpa_required) "
                "VALUES (:id, 'Staleness Smoke University', :min_cgpa)"
            ),
            {"id": university_id, "min_cgpa": min_cgpa_required},
        )


async def _seed_stored_alumnus(
    engine: AsyncEngine, university_id: str, alumni_id: str, batch_id: str, alumni_cgpa: float
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO alumni_profiles "
                "(alumni_id, master_university_id, enrolled_course, intake, degree_level, "
                " alumni_cgpa, raw_success_story_text) "
                "VALUES (:aid, :uid, 'MSc Data Science', 'Sept 2026', 'MSc', :cgpa, "
                " 'A real success story for the requirement-staleness smoke test.')"
            ),
            {"aid": alumni_id, "uid": university_id, "cgpa": alumni_cgpa},
        )
        await conn.execute(
            text(
                "INSERT INTO alumni_batches (batch_id, review_status, alumni_id, stored_at) "
                "VALUES (:bid, 'stored', :aid, CURRENT_TIMESTAMP)"
            ),
            {"bid": batch_id, "aid": alumni_id},
        )


async def _cleanup(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        # alumni_batches.alumni_id references alumni_profiles with no
        # ON DELETE CASCADE -- must clear batches first, same FK order
        # test_retry_sync_smoke.py's own cleanup already documents.
        await conn.execute(
            text(
                "DELETE FROM alumni_batches WHERE alumni_id IN "
                "(SELECT alumni_id FROM alumni_profiles WHERE master_university_id = :id)"
            ),
            {"id": university_id},
        )
        await conn.execute(
            text("DELETE FROM alumni_profiles WHERE master_university_id = :id"),
            {"id": university_id},
        )
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


async def _scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-staleness-smoke-{uuid4().hex[:8]}"
    try:
        # requirement is unambiguously percentage-scale (>10); alumnus's own
        # CGPA (85%) clears it comfortably at seed time
        await _seed_university(engine, university_id, min_cgpa_required=65.0)
        alumni_id = f"alm-staleness-smoke-{uuid4().hex[:8]}"
        batch_id = f"bat-staleness-smoke-{uuid4().hex[:8]}"
        await _seed_stored_alumnus(engine, university_id, alumni_id, batch_id, alumni_cgpa=85.0)

        stored = await alumni.list_stored(engine)
        batch = next(b for b in stored if b.batch_id == batch_id)
        assert batch.alumnus_meets_current_requirements is True

        # the university tightens its requirement past this alumnus's own
        # CGPA -- exactly what a real scrape+cutover or manual edit does
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE university_metadata SET min_cgpa_required = 90 "
                    "WHERE master_university_id = :id"
                ),
                {"id": university_id},
            )

        stored_after = await alumni.list_stored(engine)
        batch_after = next(b for b in stored_after if b.batch_id == batch_id)
        # computed fresh on this read -- no caching, no stale flag to clear
        assert batch_after.alumnus_meets_current_requirements is False
    finally:
        await _cleanup(engine, university_id)


def test_alumnus_requirement_check_recomputes_live_on_every_read() -> None:
    asyncio.run(_scenario())
