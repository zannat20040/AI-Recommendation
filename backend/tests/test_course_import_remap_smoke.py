"""Smoke test: re-mapping a CRM university group to a DIFFERENT production
university auto-deletes the stale courses it previously imported, wherever
they're sitting -- against real Postgres. Real incident this fixes
(2026-09-27): a CRM group was mapped to the wrong production university;
correcting the mapping used to leave the wrongly-imported courses behind
forever with no reliable way to find them. See course_entry_import.py's
own comment on update_mapping and course_entries.py's
delete_crm_sourced_entries_by_crm_university_id.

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
from app.services import course_entry_import as import_service
from app.services.course_entries import CourseEntryFields
from app.services.universities import UniversityCreate, create_university

pytestmark = pytest.mark.smoke

_CRM_UNIVERSITY_ID = 999_001  # not a real CRM id -- test-only, cleaned up via the mapping key below
_SOURCE_KEY = f"crm:{_CRM_UNIVERSITY_ID}"

_FIELDS = {
    "course_details": {
        "course_name": "MSc Data Science",
        "degree_level": "Postgraduate",
        "duration": "1 year",
        "intakes": ["September 2026"],
        "study_mode": "Full-time",
        "campus": "",
    },
    "entry_requirements": {"academic": "2:2", "required_documents": []},
    "fees": {"tuition_annual_gbp": 20000},
    "scholarships": [],
    "accommodation": {},
    "important_dates": {},
    "enrolment": {},
}


async def _course_entry_ids(engine: AsyncEngine, master_university_id: str) -> list[int]:
    entries = await course_entries_service.list_course_entries(engine, master_university_id)
    return [e.id for e in entries]


async def _cleanup(engine: AsyncEngine, *university_ids: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM course_import_university_mapping WHERE source_key = :key"),
            {"key": _SOURCE_KEY},
        )
        for uid in university_ids:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": uid},
            )


async def _scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    wrong_id: str | None = None
    correct_id: str | None = None
    try:
        wrong = await create_university(
            engine,
            UniversityCreate(
                university_name=f"Remap Smoke Wrong Uni {uuid4().hex[:6]}", country="United Kingdom"
            ),
        )
        correct = await create_university(
            engine,
            UniversityCreate(
                university_name=f"Remap Smoke Correct Uni {uuid4().hex[:6]}",
                country="United Kingdom",
            ),
        )
        wrong_id, correct_id = wrong.master_university_id, correct.master_university_id

        # A manually-created entry under the WRONG university -- must
        # survive everything below untouched (no crm_university_id at all).
        manual_entry = await course_entries_service.create_course_entry(
            engine, wrong_id, CourseEntryFields.model_validate(_FIELDS), source="manual"
        )

        # A real CRM-sourced entry, tagged with the test CRM university id,
        # imported (wrongly) under `wrong_id`.
        crm_entry = await course_entries_service.create_course_entry(
            engine,
            wrong_id,
            CourseEntryFields.model_validate(_FIELDS),
            source="crm",
            crm_course_id=555_001,
            crm_university_id=_CRM_UNIVERSITY_ID,
        )

        # Step 1: map the CRM group to the (wrong) university -- this is
        # the FIRST mapping decision for this source_key, so no deletion
        # should fire yet (nothing to compare against).
        await import_service.update_mapping(
            engine,
            {_SOURCE_KEY: import_service.MappingEntry(master_university_id=wrong_id)},
        )
        assert crm_entry.id in await _course_entry_ids(engine, wrong_id)

        # Step 2: correct the mapping to `correct_id` -- the CRM-sourced
        # entry must be deleted from wherever it was (wrong_id); the manual
        # one must survive completely untouched.
        await import_service.update_mapping(
            engine,
            {_SOURCE_KEY: import_service.MappingEntry(master_university_id=correct_id)},
        )

        remaining_under_wrong = await _course_entry_ids(engine, wrong_id)
        assert crm_entry.id not in remaining_under_wrong
        assert manual_entry.id in remaining_under_wrong  # untouched

        # Nothing was created under correct_id by the remap itself -- that
        # only happens on the NEXT real sync/commit, not by update_mapping.
        assert await _course_entry_ids(engine, correct_id) == []

        # Step 3: re-mapping to the SAME university again must not delete
        # anything (no actual change in master_university_id).
        new_manual = await course_entries_service.create_course_entry(
            engine, correct_id, CourseEntryFields.model_validate(_FIELDS), source="manual"
        )
        await import_service.update_mapping(
            engine,
            {_SOURCE_KEY: import_service.MappingEntry(master_university_id=correct_id)},
        )
        assert new_manual.id in await _course_entry_ids(engine, correct_id)
    finally:
        if wrong_id is not None and correct_id is not None:
            await _cleanup(engine, wrong_id, correct_id)
        await engine.dispose()


def test_remap_deletes_stale_crm_courses_but_keeps_manual_ones() -> None:
    asyncio.run(_scenario())
