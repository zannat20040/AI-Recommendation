"""Smoke test: _hard_filter_universities() against REAL Postgres -- confirms
a NULL-country university is never silently excluded when a student states a
country preference. Regression test for a real bug found this session: the
preferred-country predicate was missing the same "IS NULL OR ..." guard the
visa-rejection and budget predicates already had, so an unconfirmed-country
university (a real, common data-sparsity case, not an error) failed the hard
filter outright instead of passing per the documented convention
("requirement unknown -> pass").

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services.matching_filters import _hard_filter_universities
from app.services.widget import StudentProfilePayload

pytestmark = pytest.mark.smoke

_CORE_FIELDS = {
    "name": "Filters Smoke Student",
    "email": "filters-smoke@example.com",
    "phone": "+1 000 000 0003",
    "previous_major": "Computer Science",
    "previous_degree_level": "BSc",
    "cgpa": 3.7,
    "cgpa_scale": 4.0,
    "desired_degree_level": "MSc",
    "priority": "low",
}


async def _seed_null_country_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name, country) "
                "VALUES (:id, 'NULL Country Filters Smoke University', NULL)"
            ),
            {"id": university_id},
        )


async def _cleanup_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


async def _scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-null-country-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_null_country_university(engine, university_id)
        student = StudentProfilePayload(**_CORE_FIELDS, preferred_countries=["United Kingdom"])

        result = await _hard_filter_universities(engine, student)

        assert university_id in result
    finally:
        await _cleanup_university(engine, university_id)


def test_hard_filter_universities_keeps_null_country_when_preference_stated_real_postgres() -> None:
    asyncio.run(_scenario())
