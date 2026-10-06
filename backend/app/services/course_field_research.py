"""Missing course-field web research for the autonomous pipeline agent.

Flow (confirmed buildable live, 2026-10 -- Firecrawl's own /v1/search
endpoint honors site:-restricted queries against real university domains,
using the SAME FIRECRAWL_API_KEY already configured for scraping -- zero
new vendor accounts needed):

  1. Which fields are missing -- plain code, course_entries.list_missing_
     course_fields (no AI involved in detection itself).
  2. For each of the 6 CourseEntryFields sub-categories with >=1 missing
     field, one search restricted to the university's own official domain
     (official_website_url if set, else a guess from an active whitelist
     URL) -- cuts call volume ~4-7x vs. one search per leaf field, since a
     university's tuition page typically covers deposit+tuition together.
  3. Fetch the best candidate page's content (reuses app.services.scraping.
     fetch_page_markdown -- the same Firecrawl /v1/scrape helper already
     proven for arbitrary URLs).
  4. One StructuredLLM extraction call per category, producing
     {value, evidence, confidence} per field.

Deliberately never touches scholarships/no_scholarship: a found
scholarship is a real positive finding (apply_researched_fields can add
it), but no_scholarship=True is a human-only attestation
(course_entries.CourseEntryFields' own docstring) -- a negative search
result must never set it, since a false negative there is silently
unrecoverable (unlike every other field, which just stays missing for the
next run to try again).
"""

import logging
from datetime import date
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import course_entries, scraping, whitelist
from app.services.course_entries import CourseEntry, CourseEntryFields
from app.services.llm import LLMOutputError, LLMRateLimitError, StructuredLLM

logger = logging.getLogger(__name__)

MAX_SEARCH_CANDIDATES = 5
MAX_FETCH_ATTEMPTS = 3
# Keeps one extraction call's prompt bounded regardless of how large a
# fetched page is -- same order of magnitude as other single-page LLM
# extraction call sites in this codebase.
_MAX_MARKDOWN_CHARS = 20_000

ResearchOutcome = Literal["filled", "not_found", "search_error", "extract_error"]

CATEGORY_SEARCH_HINTS: dict[str, str] = {
    "course_details": "course details duration study mode intake",
    "entry_requirements": "entry requirements IELTS admission criteria",
    "fees": "tuition fees deposit",
    "accommodation": "accommodation",
    "important_dates": "application deadline",
    "enrolment": "induction start date enrolment",
}


class ResearchedField(BaseModel):
    field_path: str
    value: Any | None = None
    source_url: str | None = None
    evidence: str | None = None
    confidence: float | None = None
    outcome: ResearchOutcome


async def firecrawl_search(settings: Settings, query: str) -> list[str]:
    """POST {firecrawl_base_url}/v1/search -- same auth/base-url as
    scraping.fetch_page_markdown's /v1/scrape call. Returns candidate
    result URLs best-first, [] on misconfiguration or an empty result set
    (never raises for "no results", only for a real transport failure)."""
    if not settings.firecrawl_api_key:
        return []
    async with httpx.AsyncClient(timeout=scraping.FIRECRAWL_SCRAPE_TIMEOUT_SECONDS) as client:
        response = await client.post(
            f"{settings.firecrawl_base_url}/v1/search",
            json={"query": query, "limit": MAX_SEARCH_CANDIDATES},
            headers={"Authorization": f"Bearer {settings.firecrawl_api_key}"},
        )
        response.raise_for_status()
    data = response.json().get("data") or []
    return [item["url"] for item in data if isinstance(item, dict) and item.get("url")]


async def official_domain(engine: AsyncEngine, master_university_id: str) -> str | None:
    """official_website_url if the admin set one (explicit source of
    truth); otherwise a guess from the host of any active whitelist URL
    (universities set up before this field existed). None if neither is
    available -- the caller skips research for that university and logs
    why, rather than searching unrestricted."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT official_website_url FROM university_metadata "
                    "WHERE master_university_id = :id"
                ),
                {"id": master_university_id},
            )
        ).first()
    if row is not None and row.official_website_url:
        return _host(row.official_website_url)
    entries = await whitelist.get_active_whitelist_entries(engine, master_university_id)
    if not entries:
        return None
    return _host(entries[0].url)


def _host(url: str) -> str:
    netloc = urlparse(url if "//" in url else f"//{url}").netloc
    return netloc[4:] if netloc.startswith("www.") else netloc


# One flat extraction schema per CourseEntryFields sub-category, each field
# paired with "_evidence"/"_confidence" siblings -- GeminiStructuredLLM's
# response_schema needs one concrete Pydantic model per call, and the
# categories' leaf fields differ in shape (str/int/float/list/date), so
# these can't be collapsed into one generic schema.


class _ExtractedCourseDetails(BaseModel):
    duration: str | None = None
    duration_evidence: str | None = None
    duration_confidence: float | None = None
    intakes: list[str] | None = None
    intakes_evidence: str | None = None
    intakes_confidence: float | None = None
    study_mode: str | None = None
    study_mode_evidence: str | None = None
    study_mode_confidence: float | None = None
    campus: str | None = None
    campus_evidence: str | None = None
    campus_confidence: float | None = None
    programme_period: str | None = None
    programme_period_evidence: str | None = None
    programme_period_confidence: float | None = None


class _ExtractedEntryRequirements(BaseModel):
    academic: str | None = None
    academic_evidence: str | None = None
    academic_confidence: float | None = None
    english_test_type: str | None = None
    english_test_type_evidence: str | None = None
    english_test_type_confidence: float | None = None
    english_min_score: float | None = None
    english_min_score_evidence: str | None = None
    english_min_score_confidence: float | None = None
    english_notes: str | None = None
    english_notes_evidence: str | None = None
    english_notes_confidence: float | None = None
    country_specific_requirements: str | None = None
    country_specific_requirements_evidence: str | None = None
    country_specific_requirements_confidence: float | None = None
    required_documents: list[str] | None = None
    required_documents_evidence: str | None = None
    required_documents_confidence: float | None = None
    additional_requirements: str | None = None
    additional_requirements_evidence: str | None = None
    additional_requirements_confidence: float | None = None


class _ExtractedFees(BaseModel):
    tuition_annual_gbp: int | None = None
    tuition_annual_gbp_evidence: str | None = None
    tuition_annual_gbp_confidence: float | None = None
    deposit_amount_gbp: int | None = None
    deposit_amount_gbp_evidence: str | None = None
    deposit_amount_gbp_confidence: float | None = None
    deposit_notes: str | None = None
    deposit_notes_evidence: str | None = None
    deposit_notes_confidence: float | None = None


class _ExtractedAccommodation(BaseModel):
    university_accommodation: str | None = None
    university_accommodation_evidence: str | None = None
    university_accommodation_confidence: float | None = None
    private_accommodation: str | None = None
    private_accommodation_evidence: str | None = None
    private_accommodation_confidence: float | None = None


class _ExtractedImportantDates(BaseModel):
    application_deadline: str | None = None  # ISO date string, e.g. "2026-09-15"
    application_deadline_evidence: str | None = None
    application_deadline_confidence: float | None = None
    scholarship_deadline: str | None = None
    scholarship_deadline_evidence: str | None = None
    scholarship_deadline_confidence: float | None = None
    deposit_deadline: str | None = None
    deposit_deadline_evidence: str | None = None
    deposit_deadline_confidence: float | None = None
    cas_deadline: str | None = None
    cas_deadline_evidence: str | None = None
    cas_deadline_confidence: float | None = None


class _ExtractedEnrolment(BaseModel):
    induction_date: str | None = None
    induction_date_evidence: str | None = None
    induction_date_confidence: float | None = None
    course_start_date: str | None = None
    course_start_date_evidence: str | None = None
    course_start_date_confidence: float | None = None
    latest_arrival_date: str | None = None
    latest_arrival_date_evidence: str | None = None
    latest_arrival_date_confidence: float | None = None


_CATEGORY_SCHEMAS: dict[str, type[BaseModel]] = {
    "course_details": _ExtractedCourseDetails,
    "entry_requirements": _ExtractedEntryRequirements,
    "fees": _ExtractedFees,
    "accommodation": _ExtractedAccommodation,
    "important_dates": _ExtractedImportantDates,
    "enrolment": _ExtractedEnrolment,
}

_DATE_FIELDS = frozenset(
    {
        "application_deadline",
        "scholarship_deadline",
        "deposit_deadline",
        "cas_deadline",
        "induction_date",
        "course_start_date",
        "latest_arrival_date",
    }
)

_EXTRACTION_SYSTEM_PROMPT = """You are extracting specific course-page facts
from a real university web page's content for one specific course.
Only report a value you can directly support with a short verbatim
quote from the page as evidence. If the page does not contain a fact,
leave that field and its evidence/confidence null -- never guess or
infer a plausible-sounding value. confidence is 0.0-1.0: how certain you
are this value is correct and current for THIS specific course (not a
different course or a generic university-wide figure that may not apply)."""


def _build_user_prompt(course_name: str, degree_level: str, markdown: str) -> str:
    return (
        f"Course: {course_name} ({degree_level})\n\n"
        f"Page content:\n{markdown[:_MAX_MARKDOWN_CHARS]}"
    )


async def research_missing_fields_for_course(
    settings: Settings,
    llm: StructuredLLM,
    entry: CourseEntry,
    domain: str,
) -> list[ResearchedField]:
    missing = course_entries.list_missing_course_fields(entry.fields)
    results: list[ResearchedField] = []

    for category, field_paths in missing.items():
        query = f'site:{domain} "{entry.course_name}" {CATEGORY_SEARCH_HINTS[category]}'
        try:
            urls = await firecrawl_search(settings, query)
        except httpx.HTTPError as exc:
            logger.warning("firecrawl search failed for %r: %s", query, exc)
            results += [ResearchedField(field_path=p, outcome="search_error") for p in field_paths]
            continue

        markdown: str | None = None
        source_url: str | None = None
        for url in urls[:MAX_FETCH_ATTEMPTS]:
            try:
                markdown = await scraping.fetch_page_markdown(settings, url)
                source_url = url
                break
            except scraping.ScrapeError:
                continue
        if markdown is None:
            results += [ResearchedField(field_path=p, outcome="not_found") for p in field_paths]
            continue

        try:
            extracted = await llm.generate_structured(
                system=_EXTRACTION_SYSTEM_PROMPT,
                user=_build_user_prompt(entry.course_name, entry.degree_level, markdown),
                schema=_CATEGORY_SCHEMAS[category],
            )
        except (LLMOutputError, LLMRateLimitError) as exc:
            logger.warning("extraction failed for category %r of %r: %s", category, query, exc)
            results += [
                ResearchedField(field_path=p, source_url=source_url, outcome="extract_error")
                for p in field_paths
            ]
            continue

        for field_path in field_paths:
            leaf = field_path.split(".")[-1]
            value = getattr(extracted, leaf, None)
            if value is None:
                results.append(
                    ResearchedField(
                        field_path=field_path, source_url=source_url, outcome="not_found"
                    )
                )
                continue
            if leaf in _DATE_FIELDS:
                try:
                    value = date.fromisoformat(value)
                except ValueError:
                    results.append(
                        ResearchedField(
                            field_path=field_path, source_url=source_url, outcome="not_found"
                        )
                    )
                    continue
            results.append(
                ResearchedField(
                    field_path=field_path,
                    value=value,
                    source_url=source_url,
                    evidence=getattr(extracted, f"{leaf}_evidence", None),
                    confidence=getattr(extracted, f"{leaf}_confidence", None),
                    outcome="filled",
                )
            )
    return results


def _set_dotted(data: dict[str, Any], dotted_path: str, value: Any) -> None:
    category, leaf = dotted_path.split(".", 1)
    data[category][leaf] = value


async def apply_researched_fields(
    engine: AsyncEngine,
    master_university_id: str,
    entry_id: int,
    researched: list[ResearchedField],
) -> CourseEntry | None:
    """Fetch-merge-write -- course_entries.update_course_entry (and the
    PUT route it backs) both take a complete CourseEntryFields, never a
    partial patch. Returns None (no write) if nothing in `researched` was
    actually filled."""
    filled = [rf for rf in researched if rf.outcome == "filled"]
    if not filled:
        return None
    entry = await course_entries.get_course_entry(engine, master_university_id, entry_id)
    raw = entry.fields.model_dump(mode="json")
    for rf in filled:
        value = rf.value
        if isinstance(value, date):
            value = value.isoformat()
        _set_dotted(raw, rf.field_path, value)
    merged = CourseEntryFields.model_validate(raw)
    return await course_entries.update_course_entry(
        engine,
        master_university_id,
        entry_id,
        merged,
        crm_course_id=entry.crm_course_id,
        crm_university_id=entry.crm_university_id,
    )
