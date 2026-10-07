"""Unit tests for course_entry_scrape_push.push_entry_to_scrape -- the
shared orchestration both the manual "push to scrape" route and the
CRM-sync auto-upload hook (course_entry_import.py) call into."""

import asyncio
from datetime import datetime

import pytest

from app.services import course_entry_scrape_push
from app.services.course_entries import (
    Accommodation,
    CourseDetails,
    CourseEntry,
    CourseEntryFields,
    Enrolment,
    EntryRequirements,
    Fees,
    ImportantDates,
)
from app.services.pdf_sources import PdfNotFoundError, PdfSourceRead


def _entry(entry_id: int = 1, pushed_pdf_source_id: str | None = None) -> CourseEntry:
    fields = CourseEntryFields(
        course_details=CourseDetails(
            course_name="MBA",
            degree_level="Postgraduate",
            duration="1 year",
            intakes=["September 2026"],
            study_mode="Full-time",
            campus="Main Campus",
        ),
        entry_requirements=EntryRequirements(academic="2:2"),
        fees=Fees(tuition_annual_gbp=20000),
        accommodation=Accommodation(),
        important_dates=ImportantDates(),
        enrolment=Enrolment(),
    )
    return CourseEntry(
        id=entry_id,
        master_university_id="uni-x",
        course_name="MBA",
        degree_level="Postgraduate",
        fields=fields,
        created_at=datetime(2026, 10, 7),
        updated_at=datetime(2026, 10, 7),
        pushed_pdf_source_id=pushed_pdf_source_id,
    )


def test_push_entry_to_scrape_first_time(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import course_entries, course_pdf, pdf_sources

    entry = _entry(pushed_pdf_source_id=None)
    calls: dict = {}

    async def fake_get_course_entry(engine, uid, eid):
        return entry

    async def fake_get_university_name(engine, uid):
        return "University of X"

    def fake_render(entry_, name):
        return b"%PDF-fake"

    def fake_filename(entry_):
        return "mba.pdf"

    async def fake_save_pdf(engine, settings, uid, filename, data):
        calls["save_pdf"] = (uid, filename, data)
        return PdfSourceRead(
            pdf_id="pdf-new-01",
            master_university_id=uid,
            original_filename=filename,
            status="active",
            uploaded_at=datetime(2026, 10, 7),
        )

    async def fake_mark_downloaded(engine, uid, eid):
        calls["marked_downloaded"] = (uid, eid)

    async def fake_set_pushed(engine, uid, eid, pdf_id):
        calls["set_pushed"] = (uid, eid, pdf_id)
        return entry.model_copy(update={"pushed_pdf_source_id": pdf_id})

    monkeypatch.setattr(course_entries, "get_course_entry", fake_get_course_entry)
    monkeypatch.setattr(course_entries, "get_university_name", fake_get_university_name)
    monkeypatch.setattr(course_pdf, "render_course_pdf", fake_render)
    monkeypatch.setattr(course_pdf, "build_course_pdf_filename", fake_filename)
    monkeypatch.setattr(pdf_sources, "save_pdf", fake_save_pdf)
    monkeypatch.setattr(course_entries, "mark_course_downloaded", fake_mark_downloaded)
    monkeypatch.setattr(course_entries, "set_pushed_pdf_source", fake_set_pushed)

    result = asyncio.run(
        course_entry_scrape_push.push_entry_to_scrape(None, None, None, "uni-x", 1)
    )
    assert result.pushed_pdf_source_id == "pdf-new-01"
    assert calls["set_pushed"] == ("uni-x", 1, "pdf-new-01")
    assert calls["marked_downloaded"] == ("uni-x", 1)


def test_push_entry_to_scrape_re_push_flags_old_source_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import course_entries, course_pdf, pdf_sources

    entry = _entry(pushed_pdf_source_id="pdf-old-01")
    flagged = []

    async def fake_get_course_entry(engine, uid, eid):
        return entry

    async def fake_get_university_name(engine, uid):
        return "University of X"

    async def fake_flag_removed(engine, settings, redis, uid, pdf_id):
        flagged.append(pdf_id)

    async def fake_save_pdf(engine, settings, uid, filename, data):
        return PdfSourceRead(
            pdf_id="pdf-new-02",
            master_university_id=uid,
            original_filename=filename,
            status="active",
            uploaded_at=datetime(2026, 10, 7),
        )

    async def fake_noop(*args, **kwargs):
        return None

    monkeypatch.setattr(course_entries, "get_course_entry", fake_get_course_entry)
    monkeypatch.setattr(course_entries, "get_university_name", fake_get_university_name)
    monkeypatch.setattr(course_pdf, "render_course_pdf", lambda e, n: b"%PDF-fake")
    monkeypatch.setattr(course_pdf, "build_course_pdf_filename", lambda e: "mba.pdf")
    monkeypatch.setattr(pdf_sources, "flag_pdf_removed", fake_flag_removed)
    monkeypatch.setattr(pdf_sources, "save_pdf", fake_save_pdf)
    monkeypatch.setattr(course_entries, "mark_course_downloaded", fake_noop)
    monkeypatch.setattr(course_entries, "set_pushed_pdf_source", fake_noop)

    asyncio.run(course_entry_scrape_push.push_entry_to_scrape(None, None, None, "uni-x", 1))
    assert flagged == ["pdf-old-01"]


def test_push_entry_to_scrape_tolerates_already_removed_old_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import course_entries, course_pdf, pdf_sources

    entry = _entry(pushed_pdf_source_id="pdf-old-01")

    async def fake_get_course_entry(engine, uid, eid):
        return entry

    async def fake_get_university_name(engine, uid):
        return "University of X"

    async def fake_flag_removed(engine, settings, redis, uid, pdf_id):
        raise PdfNotFoundError(pdf_id)

    async def fake_save_pdf(engine, settings, uid, filename, data):
        return PdfSourceRead(
            pdf_id="pdf-new-03",
            master_university_id=uid,
            original_filename=filename,
            status="active",
            uploaded_at=datetime(2026, 10, 7),
        )

    async def fake_noop(*args, **kwargs):
        return None

    monkeypatch.setattr(course_entries, "get_course_entry", fake_get_course_entry)
    monkeypatch.setattr(course_entries, "get_university_name", fake_get_university_name)
    monkeypatch.setattr(course_pdf, "render_course_pdf", lambda e, n: b"%PDF-fake")
    monkeypatch.setattr(course_pdf, "build_course_pdf_filename", lambda e: "mba.pdf")
    monkeypatch.setattr(pdf_sources, "flag_pdf_removed", fake_flag_removed)
    monkeypatch.setattr(pdf_sources, "save_pdf", fake_save_pdf)
    monkeypatch.setattr(course_entries, "mark_course_downloaded", fake_noop)
    monkeypatch.setattr(course_entries, "set_pushed_pdf_source", fake_noop)

    # must not raise even though the old pdf source was already gone
    asyncio.run(course_entry_scrape_push.push_entry_to_scrape(None, None, None, "uni-x", 1))
