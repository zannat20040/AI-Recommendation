"""Unit tests for the pipeline agent's missing-field web research --
search/fetch/extract mocked at the service-function boundary (same
convention this codebase already uses, see test_course_entry_import.py),
official_domain's own real-DB query is covered by the smoke test instead.
"""

import asyncio
from datetime import date, datetime

import httpx
import pytest

from app.core.config import Settings
from app.services import course_field_research as research
from app.services import scraping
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
from app.services.llm import LLMOutputError


def _entry(fields: CourseEntryFields) -> CourseEntry:
    return CourseEntry(
        id=1,
        master_university_id="uni-x",
        course_name="MSc Data Science",
        degree_level="Postgraduate",
        fields=fields,
        created_at=datetime(2026, 10, 4),
        updated_at=datetime(2026, 10, 4),
    )


def _fields_missing_fees() -> CourseEntryFields:
    return CourseEntryFields(
        course_details=CourseDetails(
            course_name="MSc Data Science",
            degree_level="Postgraduate",
            duration="1 year",
            intakes=["September 2026"],
            study_mode="Full-time",
            campus="Main Campus",
            programme_period="2026-27",
        ),
        entry_requirements=EntryRequirements(
            academic="2:2",
            english_test_type="IELTS",
            english_min_score=6.5,
            english_notes="n/a",
            country_specific_requirements="n/a",
            required_documents=["Transcript"],
            additional_requirements="n/a",
        ),
        fees=Fees(tuition_annual_gbp=0),  # 0 = missing, see build_fields' own sentinel
        no_scholarship=True,
        accommodation=Accommodation(university_accommodation="n/a", private_accommodation="n/a"),
        important_dates=ImportantDates(
            application_deadline=date(2026, 9, 1),
            scholarship_deadline=date(2026, 9, 1),
            deposit_deadline=date(2026, 9, 1),
            cas_deadline=date(2026, 9, 1),
        ),
        enrolment=Enrolment(
            induction_date=date(2026, 9, 1),
            course_start_date=date(2026, 9, 15),
            latest_arrival_date=date(2026, 8, 30),
        ),
    )


class _FakeLLM:
    def __init__(self, result=None, raises: Exception | None = None) -> None:
        self.model = "fake"
        self._result = result
        self._raises = raises
        self.calls: list[tuple[str, str]] = []

    async def generate_structured(self, *, system: str, user: str, schema):
        self.calls.append((system, user))
        if self._raises is not None:
            raise self._raises
        return self._result


def test_firecrawl_search_returns_urls_from_response(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(firecrawl_api_key="test-key", firecrawl_base_url="https://fake.firecrawl")

    class _FakeResponse:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"data": [{"url": "https://brunel.ac.uk/a"}, {"url": "https://brunel.ac.uk/b"}]}

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> None:
            return None

        async def post(self, url: str, json: dict, headers: dict) -> _FakeResponse:
            assert "site:" in json["query"]
            return _FakeResponse()

    monkeypatch.setattr(research.httpx, "AsyncClient", _FakeAsyncClient)
    urls = asyncio.run(research.firecrawl_search(settings, 'site:brunel.ac.uk "MSc Data Science"'))
    assert urls == ["https://brunel.ac.uk/a", "https://brunel.ac.uk/b"]


def test_firecrawl_search_returns_empty_when_not_configured() -> None:
    settings = Settings(firecrawl_api_key="")
    urls = asyncio.run(research.firecrawl_search(settings, "anything"))
    assert urls == []


def _run_research(entry: CourseEntry, llm, settings: Settings | None = None) -> list:
    return asyncio.run(
        research.research_missing_fields_for_course(
            settings or Settings(firecrawl_api_key="test-key"), llm, entry, "brunel.ac.uk"
        )
    )


def test_research_fills_field_with_evidence_and_confidence(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = _entry(_fields_missing_fees())

    async def fake_search(settings, query):
        return ["https://brunel.ac.uk/fees"]

    async def fake_fetch(settings, url):
        return "Tuition is £24,000 per year."

    monkeypatch.setattr(research, "firecrawl_search", fake_search)
    monkeypatch.setattr(scraping, "fetch_page_markdown", fake_fetch)

    extracted = research._CATEGORY_SCHEMAS["fees"](
        tuition_annual_gbp=24000,
        tuition_annual_gbp_evidence="Tuition is £24,000 per year.",
        tuition_annual_gbp_confidence=0.95,
    )
    llm = _FakeLLM(result=extracted)

    results = _run_research(entry, llm)
    by_path = {r.field_path: r for r in results}
    tuition = by_path["fees.tuition_annual_gbp"]
    assert tuition.outcome == "filled"
    assert tuition.value == 24000
    assert tuition.evidence == "Tuition is £24,000 per year."
    assert tuition.confidence == 0.95
    assert tuition.source_url == "https://brunel.ac.uk/fees"
    # deposit fields were also missing but the page/LLM said nothing about
    # them -- not_found, never silently fabricated
    assert by_path["fees.deposit_amount_gbp"].outcome == "not_found"


def test_research_marks_search_error_without_aborting(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = _entry(_fields_missing_fees())

    async def fake_search(settings, query):
        raise httpx.HTTPError("boom")

    monkeypatch.setattr(research, "firecrawl_search", fake_search)

    results = _run_research(entry, _FakeLLM())
    assert all(r.outcome == "search_error" for r in results)


def test_research_marks_not_found_when_no_page_fetches(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = _entry(_fields_missing_fees())

    async def fake_search(settings, query):
        return ["https://brunel.ac.uk/dead-link"]

    async def fake_fetch(settings, url):
        raise scraping.ScrapeError("404")

    monkeypatch.setattr(research, "firecrawl_search", fake_search)
    monkeypatch.setattr(scraping, "fetch_page_markdown", fake_fetch)

    results = _run_research(entry, _FakeLLM())
    assert all(r.outcome == "not_found" for r in results)


def test_research_marks_extract_error_on_llm_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = _entry(_fields_missing_fees())

    async def fake_search(settings, query):
        return ["https://brunel.ac.uk/fees"]

    async def fake_fetch(settings, url):
        return "some content"

    monkeypatch.setattr(research, "firecrawl_search", fake_search)
    monkeypatch.setattr(scraping, "fetch_page_markdown", fake_fetch)

    llm = _FakeLLM(raises=LLMOutputError("bad json"))
    results = _run_research(entry, llm)
    assert all(r.outcome == "extract_error" for r in results)
    assert all(r.source_url == "https://brunel.ac.uk/fees" for r in results)


def test_research_skips_categories_with_nothing_missing() -> None:
    complete_fields = CourseEntryFields(
        course_details=CourseDetails(
            course_name="MSc Data Science",
            degree_level="Postgraduate",
            duration="1 year",
            intakes=["September 2026"],
            study_mode="Full-time",
            campus="Main Campus",
            programme_period="2026-27",
        ),
        entry_requirements=EntryRequirements(
            academic="2:2",
            english_test_type="IELTS",
            english_min_score=6.5,
            english_notes="n/a",
            country_specific_requirements="n/a",
            required_documents=["Transcript"],
            additional_requirements="n/a",
        ),
        fees=Fees(tuition_annual_gbp=24000, deposit_amount_gbp=2000, deposit_notes="n/a"),
        no_scholarship=True,
        accommodation=Accommodation(university_accommodation="n/a", private_accommodation="n/a"),
        important_dates=ImportantDates(
            application_deadline=date(2026, 9, 1),
            scholarship_deadline=date(2026, 9, 1),
            deposit_deadline=date(2026, 9, 1),
            cas_deadline=date(2026, 9, 1),
        ),
        enrolment=Enrolment(
            induction_date=date(2026, 9, 1),
            course_start_date=date(2026, 9, 15),
            latest_arrival_date=date(2026, 8, 30),
        ),
    )
    entry = _entry(complete_fields)
    results = _run_research(entry, _FakeLLM())
    assert results == []


def test_apply_researched_fields_fetch_merge_write(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import course_entries

    entry = _entry(_fields_missing_fees())
    updated_calls: list = []

    async def fake_get(engine, master_university_id, entry_id):
        return entry

    async def fake_update(
        engine, master_university_id, entry_id, fields, crm_course_id=None, crm_university_id=None
    ):
        updated_calls.append(fields)
        return entry.model_copy(update={"fields": fields})

    monkeypatch.setattr(course_entries, "get_course_entry", fake_get)
    monkeypatch.setattr(course_entries, "update_course_entry", fake_update)

    researched = [
        research.ResearchedField(
            field_path="fees.tuition_annual_gbp",
            value=24000,
            source_url="https://brunel.ac.uk/fees",
            evidence="Tuition is £24,000.",
            confidence=0.9,
            outcome="filled",
        ),
        research.ResearchedField(field_path="fees.deposit_amount_gbp", outcome="not_found"),
    ]

    result = asyncio.run(research.apply_researched_fields(None, "uni-x", entry.id, researched))
    assert result is not None
    assert len(updated_calls) == 1
    merged = updated_calls[0]
    assert merged.fees.tuition_annual_gbp == 24000
    # the untouched field (not_found) must be left exactly as it was
    assert merged.fees.deposit_amount_gbp is None
    # every other field, untouched by research, survives the merge
    assert merged.course_details.course_name == "MSc Data Science"


def test_apply_researched_fields_no_write_when_nothing_filled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import course_entries

    called = False

    async def fake_update(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(course_entries, "update_course_entry", fake_update)

    researched = [
        research.ResearchedField(field_path="fees.tuition_annual_gbp", outcome="not_found")
    ]
    result = asyncio.run(research.apply_researched_fields(None, "uni-x", 1, researched))
    assert result is None
    assert called is False
