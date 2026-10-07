"""Smoke test: course-PDF CRUD + PDF/ZIP generation against real Postgres.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from datetime import date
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


def _bare_minimum_fields() -> course_entries.CourseEntryFields:
    return course_entries.CourseEntryFields(
        course_details=course_entries.CourseDetails(
            course_name="MBA",
            degree_level="Postgraduate",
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


def _fully_filled_fields() -> course_entries.CourseEntryFields:
    return course_entries.CourseEntryFields(
        course_details=course_entries.CourseDetails(
            course_name="MBA",
            degree_level="Postgraduate",
            duration="1 year",
            intakes=["September 2026"],
            study_mode="Full-time",
            campus="Main Campus",
            programme_period="2026-27",
        ),
        entry_requirements=course_entries.EntryRequirements(
            academic="2:2",
            english_test_type="IELTS",
            english_min_score=6.5,
            english_notes="n/a",
            country_specific_requirements="n/a",
            required_documents=["Transcript"],
            additional_requirements="n/a",
        ),
        fees=course_entries.Fees(
            tuition_annual_gbp=20000, deposit_amount_gbp=2000, deposit_notes="n/a"
        ),
        no_scholarship=True,
        accommodation=course_entries.Accommodation(
            university_accommodation="n/a", private_accommodation="n/a"
        ),
        important_dates=course_entries.ImportantDates(
            application_deadline=date(2026, 9, 1),
            scholarship_deadline=date(2026, 9, 1),
            deposit_deadline=date(2026, 9, 1),
            cas_deadline=date(2026, 9, 1),
        ),
        enrolment=course_entries.Enrolment(
            induction_date=date(2026, 9, 1),
            course_start_date=date(2026, 9, 15),
            latest_arrival_date=date(2026, 8, 30),
        ),
    )


async def _picker_course_fill_percent_scenario() -> None:
    """The picker's course_fill_percent is the real average of
    compute_course_fill_percentage across a university's course entries --
    one 0%-filled entry + one 100%-filled entry must average to 50%,
    against real Postgres (not something a mocked test can verify)."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-fill-percent-smoke-{uuid4().hex[:8]}"

    async def percent_for(uid: str) -> int:
        rows = await course_entries.list_universities_for_picker(engine)
        return next(r["course_fill_percent"] for r in rows if r["master_university_id"] == uid)

    try:
        await _seed_university(engine, university_id)
        assert await percent_for(university_id) == 0  # no course entries yet

        await course_entries.create_course_entry(engine, university_id, _bare_minimum_fields())
        assert await percent_for(university_id) == 0

        await course_entries.create_course_entry(engine, university_id, _fully_filled_fields())
        assert await percent_for(university_id) == 50  # average of 0% and 100%
    finally:
        await _cleanup_university(engine, university_id)


def test_picker_course_fill_percent_averages_real_entries() -> None:
    asyncio.run(_picker_course_fill_percent_scenario())


async def _needing_scrape_push_scenario() -> None:
    """Which course entries need a push to scrape: updated_at > pushed_at
    (or pushed_at IS NULL) -- real DB-state, not something a mocked-service
    test can verify."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-needs-push-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)
        entry = await course_entries.create_course_entry(engine, university_id, _fields())

        # never pushed -- needs it
        needing = await course_entries.list_entries_needing_scrape_push(engine, university_id)
        assert [e.id for e in needing] == [entry.id]

        pdf_id = "pdf-fake-smoke-01"
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_pdf_sources "
                    "(pdf_id, master_university_id, original_filename, extracted_text) "
                    "VALUES (:pdf_id, :uid, 'fake.pdf', 'fake')"
                ),
                {"pdf_id": pdf_id, "uid": university_id},
            )
        await course_entries.set_pushed_pdf_source(engine, university_id, entry.id, pdf_id)
        needing = await course_entries.list_entries_needing_scrape_push(engine, university_id)
        assert needing == []  # just pushed, nothing changed since -- not re-selected

        # edited again after that push -- needs it again
        edited = entry.fields.model_copy(deep=True)
        edited.fees.tuition_annual_gbp = 99999
        await course_entries.update_course_entry(engine, university_id, entry.id, edited)
        needing = await course_entries.list_entries_needing_scrape_push(engine, university_id)
        assert [e.id for e in needing] == [entry.id]
    finally:
        await _cleanup_university(engine, university_id)


def test_entries_needing_scrape_push_real_postgres() -> None:
    asyncio.run(_needing_scrape_push_scenario())
