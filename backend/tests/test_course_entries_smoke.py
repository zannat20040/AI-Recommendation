"""Smoke test: course-PDF CRUD + PDF/ZIP generation against real Postgres.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import course_entries, course_pdf

pytestmark = pytest.mark.smoke


def _fields() -> course_entries.CourseEntryFields:
    return course_entries.CourseEntryFields(
        course_details=course_entries.CourseDetails(
            course_name="BSc (Hons) Business Information Technology",
            degree_level="BSc",
            duration="3 years full-time",
            intakes=["September 2026", "January 2027"],
            study_mode="Full-time",
            campus="Uxbridge Campus, London",
            programme_period="Undergraduate Programmes 2026-27",
        ),
        entry_requirements=course_entries.EntryRequirements(
            academic="2:2",
            english_test_type="IELTS",
            english_min_score=6.0,
            english_notes="no component below 5.5",
            country_specific_requirements=(
                "Applicants from India and Bangladesh must additionally hold a "
                "minimum of 60% in their HSC or equivalent qualification."
            ),
            required_documents=["Degree certificate", "Transcript", "Passport"],
            additional_requirements=None,
        ),
        fees=course_entries.Fees(
            tuition_annual_gbp=17500, deposit_amount_gbp=4000, deposit_notes="non-refundable"
        ),
        scholarships=[
            course_entries.Scholarship(
                name="Brunel International Scholarship",
                eligibility="First-class or strong 2:1 equivalent academic background.",
                amount="Up to 30% tuition fee waiver",
                deadline=None,
            )
        ],
        accommodation=course_entries.Accommodation(
            university_accommodation="On-campus rooms from £145/week.",
            private_accommodation=None,
        ),
        important_dates=course_entries.ImportantDates(
            application_deadline=None,
            scholarship_deadline=None,
            deposit_deadline=None,
            cas_deadline=None,
        ),
        enrolment=course_entries.Enrolment(
            induction_date=None, course_start_date=None, latest_arrival_date=None
        ),
    )


async def _seed_university(engine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Brunel University London')"
            ),
            {"id": university_id},
        )


async def _cleanup_university(engine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


async def _crud_and_pdf_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-course-pdf-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)

        created = await course_entries.create_course_entry(engine, university_id, _fields())
        assert created.id is not None
        assert created.course_name == "BSc (Hons) Business Information Technology"
        assert created.fields.course_details.programme_period == "Undergraduate Programmes 2026-27"

        listed = await course_entries.list_course_entries(engine, university_id)
        assert len(listed) == 1
        assert listed[0].id == created.id

        # update in place -- same row, real UPDATE, not a new row
        updated_fields = created.fields.model_copy(deep=True)
        updated_fields.fees.tuition_annual_gbp = 18000
        updated = await course_entries.update_course_entry(
            engine, university_id, created.id, updated_fields
        )
        assert updated.id == created.id
        assert updated.fields.fees.tuition_annual_gbp == 18000

        async with engine.connect() as conn:
            row_count = (
                await conn.execute(
                    text(
                        "SELECT COUNT(*) FROM university_pdf_course_entries "
                        "WHERE master_university_id = :id"
                    ),
                    {"id": university_id},
                )
            ).scalar_one()
        assert row_count == 1  # update touched the same row, didn't create a second

        # PDF reflects the edit immediately -- generated fresh, never cached
        university_name = await course_entries.get_university_name(engine, university_id)
        pdf_bytes = course_pdf.render_course_pdf(updated, university_name)
        assert pdf_bytes.startswith(b"%PDF")
        filename = course_pdf.build_course_pdf_filename(updated)
        assert filename == "BSc (Hons) Business Information Technology September 2026.pdf"

        zip_bytes = course_pdf.render_courses_zip([updated], university_name)
        assert zip_bytes[:2] == b"PK"

        # real hard delete -- confirmed design, no status column exists
        await course_entries.delete_course_entry(engine, university_id, created.id)
        async with engine.connect() as conn:
            row_count_after = (
                await conn.execute(
                    text(
                        "SELECT COUNT(*) FROM university_pdf_course_entries "
                        "WHERE master_university_id = :id"
                    ),
                    {"id": university_id},
                )
            ).scalar_one()
        assert row_count_after == 0

        with pytest.raises(course_entries.CourseEntryNotFoundError):
            await course_entries.get_course_entry(engine, university_id, created.id)
    finally:
        await _cleanup_university(engine, university_id)


def test_course_entry_crud_and_pdf_real_postgres_round_trip() -> None:
    asyncio.run(_crud_and_pdf_scenario())


async def _cascade_delete_scenario() -> None:
    """FK ON DELETE CASCADE: deleting the university removes its course
    entries too, without a separate cleanup step."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-course-cascade-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)
        created = await course_entries.create_course_entry(engine, university_id, _fields())

        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": university_id},
            )

        async with engine.connect() as conn:
            remaining = (
                await conn.execute(
                    text("SELECT COUNT(*) FROM university_pdf_course_entries WHERE id = :entry_id"),
                    {"entry_id": created.id},
                )
            ).scalar_one()
        assert remaining == 0
    finally:
        await engine.dispose()


def test_deleting_university_cascades_to_course_entries() -> None:
    asyncio.run(_cascade_delete_scenario())


async def _completed_downloaded_status_scenario() -> None:
    """course_pdf_status is fully computed now (2026-09-26 redesign,
    see test_course_entries_status_smoke.py for the deep status-transition
    coverage) -- this just proves `downloaded` (the separate, coarser
    whole-ZIP flag) still round-trips through set_downloaded, and that the
    picker/list surfaces both fields under their new names."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-course-status-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)

        summary = await course_entries.set_downloaded(engine, university_id, True)
        assert summary == course_entries.CoursePdfSummary(status="pending", downloaded=True)

        summary = await course_entries.set_downloaded(engine, university_id, False)
        assert summary == course_entries.CoursePdfSummary(status="pending", downloaded=False)

        picker_rows = await course_entries.list_universities_for_picker(engine)
        row = next(r for r in picker_rows if r["master_university_id"] == university_id)
        assert row["course_pdf_status"] == "pending"
        assert row["course_pdf_downloaded"] is False
        assert row["course_entry_count"] == 0
        assert row["new_course_count"] == 0
    finally:
        await _cleanup_university(engine, university_id)


def test_completed_downloaded_status_round_trip() -> None:
    asyncio.run(_completed_downloaded_status_scenario())


async def _set_downloaded_unknown_university_scenario() -> None:
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    try:
        with pytest.raises(course_entries.universities.UniversityNotFoundError):
            await course_entries.set_downloaded(engine, "uni-does-not-exist-smoke", True)
    finally:
        await engine.dispose()


def test_set_downloaded_unknown_university_raises() -> None:
    asyncio.run(_set_downloaded_unknown_university_scenario())


async def _status_recomputes_on_mutation_scenario() -> None:
    """course_pdf_status is a pure recompute from current data on every
    create/update/delete (never a stale flag that could survive changed
    course data) -- against a REAL Postgres transaction, not a mock."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-course-reset-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)

        # _fields() itself deliberately leaves a few optional fields None
        # (used elsewhere to exercise real PDF rendering of absent
        # optional data) -- literally every field counts toward
        # completeness now, so this scenario needs a truly full one.
        full_fields = _fields().model_copy(
            update={
                "entry_requirements": _fields().entry_requirements.model_copy(
                    update={"additional_requirements": "None beyond the standard requirements."}
                ),
                "accommodation": course_entries.Accommodation(
                    university_accommodation="On-campus rooms from £145/week.",
                    private_accommodation="Private landlords available nearby.",
                ),
                "important_dates": course_entries.ImportantDates(
                    application_deadline="2026-12-01",
                    scholarship_deadline="2026-12-01",
                    deposit_deadline="2026-12-01",
                    cas_deadline="2026-12-01",
                ),
                "enrolment": course_entries.Enrolment(
                    induction_date="2027-01-10",
                    course_start_date="2027-01-15",
                    latest_arrival_date="2027-01-12",
                ),
            }
        )
        entry = await course_entries.create_course_entry(engine, university_id, full_fields)
        assert await _status(engine, university_id) == "complete"

        # a second, still-empty course reverts the university to pending
        empty_fields = course_entries.CourseEntryFields(
            course_details=course_entries.CourseDetails(
                course_name="Empty Course",
                degree_level="BSc",
                duration="",
                intakes=["Not specified"],
                study_mode="",
                campus="",
            ),
            entry_requirements=course_entries.EntryRequirements(academic=""),
            fees=course_entries.Fees(tuition_annual_gbp=0),
            accommodation=course_entries.Accommodation(),
            important_dates=course_entries.ImportantDates(),
            enrolment=course_entries.Enrolment(),
        )
        second_entry = await course_entries.create_course_entry(engine, university_id, empty_fields)
        assert await _status(engine, university_id) == "pending"

        # filling the second course back in returns it to complete
        await course_entries.update_course_entry(
            engine, university_id, second_entry.id, full_fields
        )
        assert await _status(engine, university_id) == "complete"

        # deleting it back down to one complete course keeps it complete
        await course_entries.delete_course_entry(engine, university_id, second_entry.id)
        assert await _status(engine, university_id) == "complete"
        assert entry.id  # the surviving course is still there
    finally:
        await _cleanup_university(engine, university_id)


async def _status(engine, university_id: str) -> str:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT course_pdf_status FROM university_metadata "
                    "WHERE master_university_id = :id"
                ),
                {"id": university_id},
            )
        ).one()
    return row.course_pdf_status


def test_course_pdf_status_recomputes_on_mutation() -> None:
    asyncio.run(_status_recomputes_on_mutation_scenario())


async def _picker_course_entry_count_scenario() -> None:
    """The picker's course_entry_count must track real rows in
    university_pdf_course_entries -- not a cached/derived value -- across
    create and delete, against real Postgres."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-course-count-smoke-{uuid4().hex[:8]}"

    async def count_for(uid: str) -> int:
        rows = await course_entries.list_universities_for_picker(engine)
        return next(r["course_entry_count"] for r in rows if r["master_university_id"] == uid)

    try:
        await _seed_university(engine, university_id)
        assert await count_for(university_id) == 0

        first = await course_entries.create_course_entry(engine, university_id, _fields())
        assert await count_for(university_id) == 1

        await course_entries.create_course_entry(engine, university_id, _fields())
        assert await count_for(university_id) == 2

        await course_entries.delete_course_entry(engine, university_id, first.id)
        assert await count_for(university_id) == 1
    finally:
        await _cleanup_university(engine, university_id)


def test_picker_course_entry_count_tracks_real_rows() -> None:
    asyncio.run(_picker_course_entry_count_scenario())
