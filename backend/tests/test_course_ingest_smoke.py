"""Smoke test: applying verified page extractions to the real catalog.

Excluded from the default run; `pytest -m smoke` against the BLANK local DB only.
Self-cleaning (own university, cascade delete).
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import course_ingest, courses
from app.services.course_extraction import VerifiedCourse, VerifiedIntake, VerifiedPage

pytestmark = pytest.mark.smoke

URL = "https://bil.ac.uk/courses/accounting-finance/msc-accounting-and-finance?utm_source=x"


def _page(
    fees: str | None, *, key_dates: str | None = None, inherited: bool = False
) -> VerifiedPage:
    intakes = [
        VerifiedIntake(
            intake_month=month,
            intake_year=2027,
            data=courses.IntakeData(fees=fees, key_dates=key_dates),
            inherited_fields=["fees"] if (inherited and fees) else [],
        )
        for month in (2, 10)
    ]
    return VerifiedPage(
        is_course_page=True,
        courses=[
            VerifiedCourse(
                course_name="MSc Accounting and Finance",
                degree_level="MSc",
                campus="London",
                study_mode="Full-time",
                duration="1 year",
                intakes=intakes,
            )
        ],
    )


async def _scenario() -> None:
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    uid = f"uni-ingest-smoke-{uuid4().hex[:8]}"
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata (master_university_id, university_name) "
                    "VALUES (:id, 'Ingest Smoke')"
                ),
                {"id": uid},
            )

        # first page: creates an AI-created course + both intakes, fee inherited by both
        first = await course_ingest.apply_page(
            engine, uid, URL, _page("The fee is GBP 12,000.", inherited=True), content_hash="h1"
        )
        assert (first.courses_created, first.intakes_created, first.intakes_updated) == (1, 2, 2)
        page = await courses.list_courses(engine, uid)
        course = page.items[0]
        assert course.ai_created and course.needs_review and course.intake_count == 2
        intakes = await courses.list_intakes(engine, uid, course.id)
        assert all(i.data.fees == "The fee is GBP 12,000." for i in intakes)
        assert all(i.field_provenance["fees"]["source"] == "scrape_inherited" for i in intakes)
        assert all(i.last_refresh_state == "ok" and i.last_refreshed_at for i in intakes)

        # source row: normalised url (utm dropped), upserted not duplicated
        async with engine.connect() as conn:
            sources = (
                await conn.execute(
                    text(
                        "SELECT normalized_url, content_hash FROM course_source WHERE course_id=:c"
                    ),
                    {"c": course.id},
                )
            ).all()
        assert [(s.normalized_url, s.content_hash) for s in sources] == [
            ("https://bil.ac.uk/courses/accounting-finance/msc-accounting-and-finance", "h1")
        ]

        # identical page again: nothing changes, no new history, no duplicate course
        before = [len(await courses.list_intake_history(engine, i.id)) for i in intakes]
        again = await course_ingest.apply_page(
            engine, uid, URL, _page("The fee is GBP 12,000.", inherited=True), content_hash="h1"
        )
        assert (again.courses_created, again.intakes_created, again.intakes_updated) == (0, 0, 0)
        assert again.intakes_unchanged == 2
        assert [len(await courses.list_intake_history(engine, i.id)) for i in intakes] == before
        assert (await courses.list_courses(engine, uid)).total == 1

        # the AI phrases campus/study mode differently on a later run of the SAME page:
        # it must land on the same course, not create a second one
        reworded = _page("The fee is GBP 12,000.", inherited=True)
        reworded.courses[0].campus = "7 Bedford Square, central London"
        reworded.courses[0].study_mode = "Full-time, from 2 days a week"
        await course_ingest.apply_page(engine, uid, URL, reworded, content_hash="h1b")
        assert (await courses.list_courses(engine, uid)).total == 1

        # a page that says nothing about fees must not erase them
        silent = await course_ingest.apply_page(
            engine,
            uid,
            URL,
            _page(None, key_dates="Applications close 8 January 2027."),
            content_hash="h2",
        )
        assert silent.intakes_updated == 2
        for i in await courses.list_intakes(engine, uid, course.id):
            assert i.data.fees == "The fee is GBP 12,000." and i.data.key_dates

        # a hand edit locks the field: a later scrape reports the conflict, keeps the value
        feb = intakes[0]
        await courses.update_intake_data(
            engine,
            feb.id,
            (await courses.get_intake(engine, feb.id)).data.model_copy(
                update={"fees": "GBP 9,999 (checked by phone)"}
            ),
            actor="admin",
        )
        locked = await course_ingest.apply_page(
            engine, uid, URL, _page("The fee is GBP 13,000."), content_hash="h3"
        )
        assert [(c.intake, c.field) for c in locked.locked_conflicts] == [("February 2027", "fees")]
        assert (
            await courses.get_intake(engine, feb.id)
        ).data.fees == "GBP 9,999 (checked by phone)"
        assert (
            await courses.get_intake(engine, intakes[1].id)
        ).data.fees == "The fee is GBP 13,000."

        # a successful refresh lets a deactivated intake be reactivated even when nothing changed
        await courses.set_intake_status(engine, intakes[1].id, "inactive", "paused")
        with pytest.raises(courses.ReactivationNeedsFreshDataError):
            await courses.set_intake_status(engine, intakes[1].id, "active")
        await asyncio.sleep(0.05)
        await course_ingest.apply_page(
            engine, uid, URL, _page("The fee is GBP 13,000."), content_hash="h3"
        )  # identical data, but a successful refresh
        revived = await courses.set_intake_status(engine, intakes[1].id, "active")
        assert revived.status == "active"

        # a FAILED refresh must not count as fresh data
        await courses.set_intake_status(engine, intakes[1].id, "inactive", "again")
        await asyncio.sleep(0.05)
        await courses.mark_intake_refresh_result(engine, intakes[1].id, "error", "timeout")
        with pytest.raises(courses.ReactivationNeedsFreshDataError):
            await courses.set_intake_status(engine, intakes[1].id, "active")
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": uid},
            )
        await engine.dispose()


def test_apply_page_against_real_postgres() -> None:
    asyncio.run(_scenario())
