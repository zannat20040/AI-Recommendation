"""Smoke test: facts are stored and joined into a real intake. `pytest -m smoke`, self-cleaning."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import course_ingest, courses, general_info
from app.services.course_extraction import VerifiedCourse, VerifiedIntake, VerifiedPage

pytestmark = pytest.mark.smoke


async def _scenario() -> None:
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    uid = f"uni-general-smoke-{uuid4().hex[:8]}"
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata (master_university_id, university_name) "
                    "VALUES (:id, 'General Smoke')"
                ),
                {"id": uid},
            )
        page = VerifiedPage(
            is_course_page=True,
            courses=[
                VerifiedCourse(
                    course_name="MSc Finance",
                    degree_level="MSc",
                    campus="",
                    study_mode="",
                    duration="",
                    intakes=[
                        VerifiedIntake(
                            intake_month=5,
                            intake_year=2027,
                            data=courses.IntakeData(fees="Tuition £15,000."),
                        )
                    ],
                )
            ],
        )
        report = await course_ingest.apply_page(
            engine, uid, "https://x.ac.uk/c", page, content_hash="h", source_state="ok", actor=None
        )
        fact = general_info.Fact(
            url="https://x.ac.uk/fees", field="fees", content={"text": "Deposit £3,000."}, quote="q"
        )
        await general_info.replace_page_facts(engine, uid, fact.url, [fact])
        assert await general_info.combine_for_university(engine, uid) == report.intake_ids
        assert await general_info.combine_for_university(engine, uid) == []
        intake = await courses.get_intake(engine, report.intake_ids[0])
        assert intake.data.fees == "Tuition £15,000.\nDeposit £3,000."
        assert intake.field_provenance["fees"]["base"] == "Tuition £15,000."

        await general_info.replace_page_facts(engine, uid, fact.url, [])
        await general_info.combine_for_university(engine, uid)
        intake = await courses.get_intake(engine, report.intake_ids[0])
        assert intake.data.fees == "Tuition £15,000."
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": uid},
            )
        await engine.dispose()


def test_facts_join_a_real_intake_and_leave_with_their_page() -> None:
    asyncio.run(_scenario())
