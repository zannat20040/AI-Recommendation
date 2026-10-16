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
from app.services.matching_filters import _hard_filter_alumni_candidates, _hard_filter_universities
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


async def _seed_university_with_requirement(
    engine: AsyncEngine, university_id: str, min_cgpa_required: float
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata "
                "(master_university_id, university_name, min_cgpa_required) "
                "VALUES (:id, 'Requirement Drift Filters Smoke University', :min_cgpa)"
            ),
            {"id": university_id, "min_cgpa": min_cgpa_required},
        )


async def _seed_alumnus(
    engine: AsyncEngine, university_id: str, alumni_id: str, alumni_cgpa: float
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO alumni_profiles "
                "(alumni_id, master_university_id, enrolled_course, intake, degree_level, "
                " alumni_cgpa, raw_success_story_text) "
                "VALUES (:aid, :uid, 'MSc Data Science', 'Sept 2026', 'MSc', :cgpa, "
                " 'A real success story for the requirement-drift filters smoke test.')"
            ),
            {"aid": alumni_id, "uid": university_id, "cgpa": alumni_cgpa},
        )


async def _cleanup_requirement_drift(
    engine: AsyncEngine, university_id: str, alumni_id: str
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM alumni_profiles WHERE alumni_id = :id"), {"id": alumni_id}
        )
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


async def _requirement_drift_scenario() -> None:
    """2026-10 real fix: an alumnus whose own CGPA no longer clears the
    university's CURRENT requirement must be excluded from the hard-filter
    result entirely -- never returned as a candidate at all (not hedged,
    not flagged for the LLM to soften -- simply not a match)."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-req-drift-smoke-{uuid4().hex[:8]}"
    alumni_id = f"alm-req-drift-smoke-{uuid4().hex[:8]}"
    try:
        # requirement at 90% -- well past this alumnus's real 85% -- so the
        # hard filter would already exclude this university for THIS
        # student on budget/cgpa grounds regardless; what's under test is
        # whether the alumni-side exclusion fires on alumnus-vs-university
        # comparison, not student-vs-university, so give the student a
        # CGPA that clears the university bar themselves (genuinely
        # separate dimension from the alumnus's own stale evidence).
        await _seed_university_with_requirement(engine, university_id, min_cgpa_required=90.0)
        await _seed_alumnus(engine, university_id, alumni_id, alumni_cgpa=85.0)
        # _CORE_FIELDS' own cgpa=3.7/cgpa_scale=4.0 -> student_cgpa_pct =
        # 92.5%, which clears the 90% university bar -- so if this alumnus
        # still showed up, it would ONLY be because the
        # alumnus-vs-current-requirement exclusion isn't working, not
        # because of the ordinary student-side hard filter.
        student = StudentProfilePayload(**_CORE_FIELDS)
        result = await _hard_filter_alumni_candidates(engine, student)
        assert alumni_id not in result
    finally:
        await _cleanup_requirement_drift(engine, university_id, alumni_id)


def test_hard_filter_alumni_excludes_alumnus_below_current_requirement_real_postgres() -> None:
    asyncio.run(_requirement_drift_scenario())
