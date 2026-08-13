"""Smoke test: near-miss discovery (matching.py, 2026-07-31 advisor-mode
addition) against real Postgres. Pinecone is mocked (a controlled score),
the improvement-advice LLM call is not exercised here at all -- this only
proves the real query + real deterministic gap math, cross-checked by hand
against the exact values seeded below.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services import matching_near_miss
from app.services.widget import StudentProfilePayload

pytestmark = pytest.mark.smoke


async def _seed_university(
    engine: AsyncEngine,
    university_id: str,
    *,
    name: str,
    min_cgpa_required: float | None = None,
    min_ielts_required: float | None = None,
    country: str = "United Kingdom",
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata "
                "(master_university_id, university_name, min_cgpa_required, "
                " min_ielts_required, country) "
                "VALUES (:id, :name, :cgpa, :ielts, :country)"
            ),
            {
                "id": university_id,
                "name": name,
                "cgpa": min_cgpa_required,
                "ielts": min_ielts_required,
                "country": country,
            },
        )


async def _cleanup(engine: AsyncEngine, university_ids: list[str]) -> None:
    async with engine.begin() as conn:
        for uid in university_ids:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": uid},
            )
    await engine.dispose()


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    close_id = f"uni-smoke-close-{uuid4().hex[:8]}"
    far_id = f"uni-smoke-far-{uuid4().hex[:8]}"
    real_match_id = f"uni-smoke-real-{uuid4().hex[:8]}"
    try:
        # close_id: real CGPA requirement 55%, student real 50% -- a small,
        # genuine gap (student_has computed FROM the student's own real
        # cgpa/cgpa_scale, not hardcoded).
        await _seed_university(engine, close_id, name="Close Uni", min_cgpa_required=55.0)
        # far_id: real CGPA requirement 90%, same student -- a large gap.
        await _seed_university(engine, far_id, name="Far Uni", min_cgpa_required=90.0)
        # real_match_id: no academic requirement at all, real Pinecone score
        # mocked ABOVE threshold -- must never appear as a near-miss (it's a
        # real match, not a near-miss, even though it's in the same pool).
        await _seed_university(engine, real_match_id, name="Real Match Uni")

        def _fake_raw_query(settings_, query_embedding, university_ids):
            return [
                SimpleNamespace(
                    id="1", score=0.99, metadata={"master_university_id": real_match_id}
                ),
            ]

        monkeypatch.setattr(matching_near_miss, "_query_universities_raw_sync", _fake_raw_query)

        student = StudentProfilePayload(
            name="Smoke Test Student",
            email="smoke@example.com",
            phone="+1 000 000 0000",
            previous_major="Computer Science",
            previous_degree_level="BSc",
            cgpa=2.0,
            cgpa_scale=4.0,  # 50% -- real, independently computable
            desired_degree_level="MSc",
            priority="low",
        )

        result = await matching_near_miss._find_near_miss_universities(
            engine, settings, student, query_embedding=[0.0], exclude_university_ids=set()
        )

        by_id = {u.master_university_id: u for u in result}
        assert real_match_id not in by_id  # a real match, never a near-miss

        assert close_id in by_id
        close_gap = by_id[close_id].gaps[0]
        assert close_gap.field == "cgpa"
        assert close_gap.required == 55.0
        assert close_gap.student_has == pytest.approx(50.0)  # cross-checked: 2.0/4.0*100
        assert close_gap.gap_fraction == pytest.approx((55.0 - 50.0) / 55.0)

        assert far_id in by_id
        far_gap = by_id[far_id].gaps[0]
        assert far_gap.required == 90.0
        assert far_gap.gap_fraction == pytest.approx((90.0 - 50.0) / 90.0)

        # ranked smallest-gap-first: close (small gap) before far (large gap)
        ids_in_order = [u.master_university_id for u in result]
        assert ids_in_order.index(close_id) < ids_in_order.index(far_id)
    finally:
        await _cleanup(engine, [close_id, far_id, real_match_id])


def test_find_near_miss_universities_real_gaps_cross_checked_against_seeded_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_scenario(monkeypatch))
