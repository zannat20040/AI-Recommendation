"""Smoke test: the fully-automatic course_pdf_status computation, the
New/Updated download badge, and crm_course_id-keyed removal detection --
against real Postgres, since these are the load-bearing pieces of the
2026-09-26 real-CRM-integration redesign (migrations 8b35c5b180c3,
9fc5c57fc33c) and deserve more than a mocked-service route test.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services import course_entries as course_entries_service
from app.services.course_entries import CourseEntryFields
from app.services.universities import UniversityCreate, create_university

pytestmark = pytest.mark.smoke

_UNFILLED = {
    "course_details": {
        "course_name": "MBA",
        "degree_level": "Postgraduate",
        "duration": "",
        "intakes": ["Not specified"],
        "study_mode": "",
        "campus": "",
        "programme_period": "",
    },
    "entry_requirements": {"academic": "", "required_documents": []},
    "fees": {"tuition_annual_gbp": 0},
    "scholarships": [],
    "accommodation": {},
    "important_dates": {},
    "enrolment": {},
}

_FULL = {
    "course_details": {
        "course_name": "MBA",
        "degree_level": "Postgraduate",
        "duration": "1 year",
        "intakes": ["September 2026"],
        "study_mode": "Full-time",
        "campus": "Main Campus",
        "programme_period": "Postgraduate Programmes 2026-27",
    },
    "entry_requirements": {
        "academic": "2:2 or above",
        "english_test_type": "IELTS",
        "english_min_score": 6.5,
        "english_notes": "No band below 6.0",
        "country_specific_requirements": "Some requirement",
        "required_documents": ["Passport"],
        "additional_requirements": "Extra",
    },
    "fees": {"tuition_annual_gbp": 24500, "deposit_amount_gbp": 500, "deposit_notes": "Refundable"},
    "scholarships": [{"name": "Merit", "eligibility": "Top 10%", "amount": "1000 GBP"}],
    "accommodation": {
        "university_accommodation": "Guaranteed",
        "private_accommodation": "Available",
    },
    "important_dates": {
        "application_deadline": "2026-12-01",
        "scholarship_deadline": "2026-12-01",
        "deposit_deadline": "2026-12-01",
        "cas_deadline": "2026-12-01",
    },
    "enrolment": {
        "induction_date": "2027-01-10",
        "course_start_date": "2027-01-15",
        "latest_arrival_date": "2027-01-12",
    },
}


async def _course_pdf_status(engine: AsyncEngine, university_id: str) -> str:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT course_pdf_status FROM university_metadata "
                    "WHERE master_university_id = :id"
                ),
                {"id": university_id},
            )
        ).first()
    assert row is not None
    return row.course_pdf_status


async def _scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id: str | None = None
    try:
        created = await create_university(
            engine,
            UniversityCreate(
                university_name=f"Course Status Smoke Uni {uuid4().hex[:6]}",
                country="United Kingdom",
            ),
        )
        university_id = created.master_university_id

        # A brand-new university with zero courses starts pending.
        assert await _course_pdf_status(engine, university_id) == "pending"

        # ── a 0%-filled course (exactly what a fresh CRM sync inserts
        # before the data team fills anything in) keeps it pending ──
        entry1 = await course_entries_service.create_course_entry(
            engine,
            university_id,
            CourseEntryFields.model_validate(_UNFILLED),
            source="crm",
            crm_course_id=501,
        )
        assert await _course_pdf_status(engine, university_id) == "pending"

        # ── filling in every counted field on the only course flips the
        # WHOLE university straight to complete ──
        entry1 = await course_entries_service.update_course_entry(
            engine, university_id, entry1.id, CourseEntryFields.model_validate(_FULL)
        )
        assert await _course_pdf_status(engine, university_id) == "complete"
        assert entry1.crm_course_id == 501  # update_course_entry(crm_course_id=None) preserves it

        # ── adding a second, still-empty course reverts to pending --
        # this is the "adding a course auto-reverts status downward" rule ──
        entry2 = await course_entries_service.create_course_entry(
            engine,
            university_id,
            CourseEntryFields.model_validate(_UNFILLED),
            source="crm",
            crm_course_id=502,
        )
        assert await _course_pdf_status(engine, university_id) == "pending"

        # ── filling entry2 partially (not fully) -> partially_complete,
        # never pending (no course left at literally 0%) and never
        # complete (not every course is at 100%) ──
        await course_entries_service.update_course_entry(
            engine,
            university_id,
            entry2.id,
            CourseEntryFields.model_validate(_FULL).model_copy(
                update={
                    "course_details": CourseEntryFields.model_validate(
                        _FULL
                    ).course_details.model_copy(update={"duration": ""})
                }
            ),
        )
        assert await _course_pdf_status(engine, university_id) == "partially_complete"

        # ── deleting the still-incomplete course brings it back to
        # complete (only entry1 remains, and it's 100%) ──
        await course_entries_service.delete_course_entry(engine, university_id, entry2.id)
        assert await _course_pdf_status(engine, university_id) == "complete"

        # ── New/Updated badge: never downloaded -> "new" ──
        fresh = await course_entries_service.get_course_entry(engine, university_id, entry1.id)
        assert fresh.badge == "new"

        # downloading clears it
        await course_entries_service.mark_course_downloaded(engine, university_id, entry1.id)
        downloaded = await course_entries_service.get_course_entry(engine, university_id, entry1.id)
        assert downloaded.badge is None
        assert downloaded.last_downloaded_at is not None

        # editing again after download re-flags it as "updated", not "new"
        edited = await course_entries_service.update_course_entry(
            engine, university_id, entry1.id, CourseEntryFields.model_validate(_FULL)
        )
        assert edited.badge == "updated"

        # ── crm_course_id-keyed removal detection (sync_crm_seen) --
        # entry1 (crm_course_id=501) missing from this sync's seen set
        # must be flagged pending_removal; listing it again clears that ──
        await course_entries_service.sync_crm_seen(engine, university_id, seen_crm_ids=set())
        pending = await course_entries_service.list_pending_removal(engine, university_id)
        assert [e.id for e in pending] == [entry1.id]

        await course_entries_service.sync_crm_seen(engine, university_id, seen_crm_ids={501})
        pending_after = await course_entries_service.list_pending_removal(engine, university_id)
        assert pending_after == []
    finally:
        if university_id is not None:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                    {"id": university_id},
                )
        await engine.dispose()


def test_course_pdf_status_and_badges_against_real_db() -> None:
    asyncio.run(_scenario())
