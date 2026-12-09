"""Smoke test: intake-based course catalog against real Postgres.

Excluded from the default run; use `pytest -m smoke`. Requires migrations at
head. Per the rollout rule (docs/adr-intake-based-courses.md decision 7) run
it ONLY against the blank local database, e.g.
DATABASE_URL=postgresql+asyncpg://.../ai_recom_blank. Self-cleaning: it
creates its own university and deletes it (cascading) at the end.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import courses

pytestmark = pytest.mark.smoke


async def _scenario() -> None:
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    uid = f"uni-courses-smoke-{uuid4().hex[:8]}"
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata (master_university_id, university_name) "
                    "VALUES (:id, 'Smoke University')"
                ),
                {"id": uid},
            )

        # identity: same course, different campus/mode are DIFFERENT courses;
        # '&' vs 'and' and casing are the SAME course
        body = courses.CourseCreate(
            course_name="MSc Accounting & Finance",
            degree_level="MSc",
            campus="London",
            study_mode="Full-time",
            duration="1 year",
        )
        course = await courses.create_course(engine, uid, body)
        with pytest.raises(courses.CourseAlreadyExistsError):
            await courses.create_course(
                engine, uid, body.model_copy(update={"course_name": "msc accounting AND finance"})
            )
        other = await courses.create_course(
            engine, uid, body.model_copy(update={"study_mode": "Part-time"})
        )
        assert other.id != course.id
        ai = await courses.create_course(
            engine, uid, body.model_copy(update={"campus": "Dundee"}), ai_created=True
        )
        assert ai.ai_created and ai.needs_review
        # the same campus worded differently, and the same mode worded differently: still ONE course
        with pytest.raises(courses.CourseAlreadyExistsError):
            await courses.create_course(
                engine,
                uid,
                body.model_copy(
                    update={"campus": "Central London", "study_mode": "full time, evenings"}
                ),
            )

        # intake uniqueness + range
        intake = await courses.create_intake(
            engine, uid, course.id, courses.IntakeCreate(intake_month=10, intake_year=2027)
        )
        assert intake.label == "October 2027" and intake.status == "active"
        with pytest.raises(courses.IntakeAlreadyExistsError):
            await courses.create_intake(
                engine, uid, course.id, courses.IntakeCreate(intake_month=10, intake_year=2027)
            )
        feb = await courses.create_intake(
            engine, uid, course.id, courses.IntakeCreate(intake_month=2, intake_year=2027)
        )
        ordered = await courses.list_intakes(engine, uid, course.id)
        assert [i.id for i in ordered] == [feb.id, intake.id]  # chronological

        # a term intake sits beside month intakes: never a duplicate of one, unique on its own
        fall = await courses.create_intake(
            engine, uid, course.id, courses.IntakeCreate(intake_term="fall", intake_year=2027)
        )
        assert fall.label == "Fall 2027" and fall.intake_month is None
        with pytest.raises(courses.IntakeAlreadyExistsError):
            await courses.create_intake(
                engine, uid, course.id, courses.IntakeCreate(intake_term="fall", intake_year=2027)
            )
        spring = await courses.create_intake(
            engine, uid, course.id, courses.IntakeCreate(intake_term="spring", intake_year=2027)
        )
        found = await courses.find_intake(engine, course.id, None, 2027, "fall")
        assert found is not None and found.id == fall.id
        assert await courses.find_intake(engine, course.id, 10, 2027) is not None
        assert [i.id for i in await courses.list_intakes(engine, uid, course.id)] == [
            feb.id,
            intake.id,
            fall.id,
            spring.id,
        ]
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM course_intake WHERE id IN (:a, :b)"),
                {"a": fall.id, "b": spring.id},
            )

        # editing one intake never touches its sibling
        edited = await courses.update_intake_data(
            engine,
            intake.id,
            courses.IntakeData(
                fees="GBP 12,000 per year.", key_dates="Applications close 1 September 2027."
            ),
            actor="tester",
        )
        assert edited.data.fees == "GBP 12,000 per year."
        assert edited.field_provenance["fees"]["locked"] is True
        assert (await courses.get_intake(engine, feb.id)).data.fees is None

        # no-op edit: no new history row
        before = len(await courses.list_intake_history(engine, intake.id))
        await courses.update_intake_data(engine, intake.id, edited.data)
        assert len(await courses.list_intake_history(engine, intake.id)) == before

        history = await courses.list_intake_history(engine, intake.id)
        assert history[0].diff["fields"]["fees"] == {"old": None, "new": "GBP 12,000 per year."}

        # status: deactivate, then reactivation is refused until data changes
        off = await courses.set_intake_status(engine, intake.id, "inactive", "not offered")
        assert off.status == "inactive" and off.inactive_at is not None
        with pytest.raises(courses.ReactivationNeedsFreshDataError):
            await courses.set_intake_status(engine, intake.id, "active")
        await asyncio.sleep(0.05)
        await courses.update_intake_data(
            engine, intake.id, edited.data.model_copy(update={"fees": "GBP 12,500 per year."})
        )
        back = await courses.set_intake_status(engine, intake.id, "active")
        assert back.status == "active" and back.inactive_at is None

        # list is a page of summaries with counts
        page = await courses.list_courses(engine, uid, q="accounting", limit=2, offset=0)
        assert page.total == 3 and len(page.items) == 2
        first = next(i for i in page.items if i.id == course.id)
        assert first.intake_count == 2 and first.active_intake_count == 2

        # rename into an existing identity is refused
        with pytest.raises(courses.CourseAlreadyExistsError):
            await courses.update_course(
                engine,
                uid,
                other.id,
                courses.CourseUpdate(**body.model_dump()),
            )

        # DB-level guards hold even if the service were bypassed
        async with engine.begin() as conn:
            with pytest.raises(Exception, match="status_check"):
                await conn.execute(
                    text("UPDATE course_intake SET status = 'flagged' WHERE id = :i"),
                    {"i": intake.id},
                )
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": uid},
            )
        await engine.dispose()


def test_courses_scenario_against_real_postgres() -> None:
    asyncio.run(_scenario())
