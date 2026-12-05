"""Smoke test: intake push + delete ordering against real Postgres.

Excluded from the default run; `pytest -m smoke`, against the BLANK local
database only (docs/adr-intake-based-courses.md decision 7). Real PDF render,
real pdf_sources rows; the Celery enqueue and the Pinecone-touching
flag_pdf_removed are replaced (the latter by a recorder that also proves the
catalog row still existed when it ran -- the Pinecone-before-Postgres order).
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings, get_settings
from app.services import courses, intake_push

pytestmark = pytest.mark.smoke


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings: Settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    uid = f"uni-push-smoke-{uuid4().hex[:8]}"
    enqueued: list[str] = []
    flagged: list[tuple[str, bool]] = []

    async def fake_enqueue(redis: object, university_id: str, pdf_id: str):
        enqueued.append(pdf_id)
        return "enqueued", "task-x"

    async def recording_flag(
        engine_: object, settings_: object, redis: object, u: str, pdf_id: str
    ):
        async with engine.connect() as conn:
            still_there = (
                await conn.execute(
                    text("SELECT COUNT(*) FROM course_intake WHERE pushed_pdf_source_id = :p"),
                    {"p": pdf_id},
                )
            ).scalar_one()
        flagged.append((pdf_id, bool(still_there)))

    monkeypatch.setattr("app.services.intake_push._enqueue_scrape", fake_enqueue)
    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", recording_flag)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata (master_university_id, university_name) "
                    "VALUES (:id, 'Push Smoke University')"
                ),
                {"id": uid},
            )
        course = await courses.create_course(
            engine,
            uid,
            courses.CourseCreate(
                course_name="MSc Management",
                degree_level="MSc",
                campus="London",
                study_mode="Full-time",
                duration="1 year",
            ),
        )
        oct_ = await courses.create_intake(
            engine, uid, course.id, courses.IntakeCreate(intake_month=10, intake_year=2027)
        )
        feb = await courses.create_intake(
            engine, uid, course.id, courses.IntakeCreate(intake_month=2, intake_year=2027)
        )
        await courses.update_intake_data(
            engine, oct_.id, courses.IntakeData(fees="The fee is 11000 pounds for October.")
        )
        await courses.update_intake_data(
            engine, feb.id, courses.IntakeData(fees="The fee is 9000 pounds for February.")
        )

        async def push(intake_id: int) -> intake_push.PushResult:
            return await intake_push.push_intake(engine, settings, None, uid, course.id, intake_id)  # type: ignore[arg-type]

        async def pdf_text(pdf_id: str) -> str:
            async with engine.connect() as conn:
                return (
                    await conn.execute(
                        text("SELECT extracted_text FROM university_pdf_sources WHERE pdf_id=:p"),
                        {"p": pdf_id},
                    )
                ).scalar_one()

        first = await push(oct_.id)
        other = await push(feb.id)
        assert first.pdf_id != other.pdf_id  # one source PER INTAKE
        assert "October 2027 intake" in await pdf_text(first.pdf_id)
        assert "11000 pounds" in await pdf_text(first.pdf_id)
        assert "11000" not in await pdf_text(other.pdf_id)  # intakes never bleed together
        assert first.intake.needs_push is False

        # edit + re-push: SAME pdf_id, new content, no extra source row
        await courses.update_intake_data(
            engine, oct_.id, courses.IntakeData(fees="The fee is 12500 pounds for October.")
        )
        assert (await courses.get_intake(engine, oct_.id)).needs_push is True
        again = await push(oct_.id)
        assert again.pdf_id == first.pdf_id
        assert "12500 pounds" in await pdf_text(again.pdf_id)
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT COUNT(*) FROM university_pdf_sources WHERE master_university_id=:u"
                    ),
                    {"u": uid},
                )
            ).scalar_one()
        assert rows == 2
        assert enqueued == [first.pdf_id, other.pdf_id, first.pdf_id]

        # inactive cannot be pushed
        await intake_push.change_status(
            engine, settings, None, uid, feb.id, "inactive", "not offered", "t"  # type: ignore[arg-type]
        )
        assert flagged == [(other.pdf_id, True)]  # flagged while the row still existed
        with pytest.raises(intake_push.IntakeInactiveError):
            await push(feb.id)

        # delete: flag FIRST (row still present), then the catalog row goes
        await intake_push.delete_intake(engine, settings, None, uid, course.id, oct_.id)  # type: ignore[arg-type]
        assert flagged[-1] == (first.pdf_id, True)
        remaining = await courses.list_intakes(engine, uid, course.id)
        assert [i.id for i in remaining] == [feb.id]

        await intake_push.delete_course(engine, settings, None, uid, course.id)  # type: ignore[arg-type]
        async with engine.connect() as conn:
            left = (
                await conn.execute(
                    text("SELECT COUNT(*) FROM course WHERE master_university_id=:u"), {"u": uid}
                )
            ).scalar_one()
        assert left == 0
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": uid},
            )
        await engine.dispose()


def test_intake_push_against_real_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_scenario(monkeypatch))
