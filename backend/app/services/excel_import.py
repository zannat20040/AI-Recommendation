"""Sprint 9: bootstrap-import universities from the Data team's HSEDU Excel
rollup (docs/roadmap.md). A one-time ingestion path, structurally a sibling
to app.services.scraping.run_scrape -- same insert_staging_chunks ->
upsert_chunk_embeddings -> run_cutover sequence, with "fetch from Firecrawl"
and "delta-check LLM call" replaced by "read this row from the Excel" and
the two real LLM calls below.

Real investigation (this session) found the source file is a genuinely
messy, lossy rollup: no column is a clean, directly-copyable value, and at
least 3 of 275 rows have a real identity-corruption bug (source_slug names
one university but Name/Country/City describe a completely different real
institution) -- naive string-similarity matching misses these. Hence the
two-pass design: a real LLM identity-validation check BEFORE import (never
auto-fix, never auto-drop -- a flagged row is simply skipped, for a human
to resolve later), then a real LLM extraction pass per university.
"""

import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Literal

from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import cutover, universities
from app.services.llm import LLMRateLimitError, StructuredLLM
from app.services.metadata_delta import ExtractedUniversityMetadata
from app.services.scraping import ChunkSource, insert_staging_chunks, upsert_chunk_embeddings
from app.services.universities import UniversityCreate, UniversityRead

_SPREADSHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

# Columns carried into the per-university narrative content for chunking --
# everything a student/counselor could plausibly need grounded, including
# content that couldn't become a clean structured value (Sprint 8 Part B's
# program-tagging applies automatically once this goes through
# insert_staging_chunks, same as real-scraped content).
NARRATIVE_COLUMNS = (
    "University Name",
    "Country",
    "City",
    "Campus Type",
    "Location (full address or coordinates)",
    "Global Rankings (QS, THE)",
    "Academic Requirements",
    "Minimum CGPA",
    "English Proficiency (IELTS, PTE, Duolingo with minimum scores)",
    "Standardized Test Requirements",
    "Study Gap Policy",
    "Average Annual Tuition Fee (with currency)",
    "Scholarship Information",
    "Estimated Monthly Living Expenses",
    "Installment Plan Availability",
    "Post-study Work Permit Duration",
    "Employability Rate",
    "Top Industry Links",
    "Part-time Work Opportunities",
    "Visa Success Rate",
    "CAS Turnaround Time",
    "Interview Requirements",
    "Pros",
    "Cons",
    "Student Sentiment",
)

# Columns fed to the extraction LLM call -- a subset of NARRATIVE_COLUMNS,
# the ones that could plausibly contain a genuinely structured value.
EXTRACTION_COLUMNS = (
    "Academic Requirements",
    "Minimum CGPA",
    "English Proficiency (IELTS, PTE, Duolingo with minimum scores)",
    "Standardized Test Requirements",
    "Study Gap Policy",
    "Average Annual Tuition Fee (with currency)",
    "Scholarship Information",
    "Estimated Monthly Living Expenses",
)

_NOT_AVAILABLE = "not available in source data"


# ── row parsing (stdlib zipfile + xml.etree -- no new dependency needed) ──


def _col_letters_to_index(ref: str) -> int:
    letters = re.match(r"([A-Z]+)", ref).group(1)  # type: ignore[union-attr]
    index = 0
    for ch in letters:
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return index - 1


def parse_excel_rows(path: str) -> list[dict[str, str | None]]:
    """Real column-name-keyed rows from the raw .xlsx -- no openpyxl/pandas
    dependency; an .xlsx is a zip of XML, and stdlib zipfile+xml.etree reads
    it directly. Row 1 is the header; every subsequent row becomes one dict
    keyed by header name (missing/empty cells are simply absent, so callers
    use .get(...))."""
    with zipfile.ZipFile(path) as archive:
        shared_xml = archive.read("xl/sharedStrings.xml")
        sheet_xml = archive.read("xl/worksheets/sheet1.xml")

    shared_root = ET.fromstring(shared_xml)
    shared_strings = [
        "".join((t.text or "") for t in si.findall(f".//{_SPREADSHEET_NS}t"))
        for si in shared_root.findall(f"{_SPREADSHEET_NS}si")
    ]

    def cell_value(cell: ET.Element) -> str | None:
        value = cell.find(f"{_SPREADSHEET_NS}v")
        if value is None:
            return None
        return shared_strings[int(value.text)] if cell.get("t") == "s" else value.text

    sheet_root = ET.fromstring(sheet_xml)
    rows = sheet_root.find(f"{_SPREADSHEET_NS}sheetData").findall(f"{_SPREADSHEET_NS}row")  # type: ignore[union-attr]
    headers = [cell_value(c) for c in rows[0].findall(f"{_SPREADSHEET_NS}c")]

    parsed: list[dict[str, str | None]] = []
    for row in rows[1:]:
        entry: dict[str, str | None] = {}
        for cell in row.findall(f"{_SPREADSHEET_NS}c"):
            index = _col_letters_to_index(cell.get("r"))  # type: ignore[arg-type]
            if index < len(headers) and headers[index] is not None:
                entry[headers[index]] = cell_value(cell)  # type: ignore[index]
        parsed.append(entry)
    return parsed


def _is_present(value: str | None) -> bool:
    return bool(value) and value.strip().lower() != _NOT_AVAILABLE


# ── identity validation (real LLM call 1 of 2) ──


class IdentityValidation(BaseModel):
    coherent: bool = Field(
        description=(
            "True if University Name + Country + City + the row's own content "
            "coherently describe ONE real institution whose identity genuinely "
            "matches what source_slug implies. False if there's a real "
            "mismatch -- e.g. Name/Country/City clearly describe a different "
            "real institution than source_slug names."
        )
    )
    concern: str | None = Field(
        default=None,
        description=(
            "If coherent is False, a one-sentence explanation of exactly what's "
            "mismatched (e.g. which fields point to a different institution). "
            "None if coherent is True."
        ),
    )


VALIDATION_SYSTEM_PROMPT = """\
You check whether a university data row's identity fields are internally \
consistent and match what its source_slug implies.

source_slug is a URL-style slug derived from the university's real name \
(e.g. "university-of-hertfordshire" implies "University of Hertfordshire"). \
Check whether University Name, Country, City, and the row's own descriptive \
content all coherently describe that SAME real institution -- not a \
plausible-sounding but different one. A city/country in a totally different \
country than the slug implies, or a University Name that is a different \
real institution (even one with a similar-sounding name), is a real \
mismatch, not a stylistic difference. Character-level name similarity is \
NOT sufficient evidence of a match -- judge the actual real-world identity."""


async def validate_identity(llm: StructuredLLM, row: dict[str, str | None]) -> IdentityValidation:
    context = (
        f"source_slug: {row.get('source_university_id')} / {row.get('source_slug')}\n"
        f"University Name: {row.get('University Name')}\n"
        f"Country: {row.get('Country')}\n"
        f"City: {row.get('City')}\n"
        f"Location: {row.get('Location (full address or coordinates)')}\n"
        f"Global Rankings: {row.get('Global Rankings (QS, THE)')}\n"
    )
    return await llm.generate_structured(
        system=VALIDATION_SYSTEM_PROMPT, user=context, schema=IdentityValidation
    )


# ── requirements extraction (real LLM call 2 of 2) --
# reuses ExtractedUniversityMetadata (metadata_delta.py) unchanged for every
# field the live delta-check already covers; adds currency-pair fields only,
# since converting currency is deterministic code's job, not the LLM's (this
# codebase never trusts an LLM's self-reported arithmetic -- see
# alumni_merge.py recomputing `conflicting` rather than trusting the model). ──

_Currency = Literal["GBP", "USD", "EUR", "AUD", "CAD"]


class ExcelImportExtraction(ExtractedUniversityMetadata):
    stated_tuition_amount: float | None = Field(
        default=None,
        description=(
            "The single, unambiguous annual tuition figure stated, if exactly "
            "one clear figure exists. Null if multiple currencies/averages are "
            "given with no single clear figure, or if not stated."
        ),
    )
    stated_tuition_currency: _Currency | None = Field(
        default=None,
        description="The currency of stated_tuition_amount. Null iff that field is null.",
    )
    stated_living_cost_amount: float | None = Field(
        default=None,
        description=(
            "A single, unambiguous ANNUAL living-cost figure, if explicitly "
            "stated (this content is often a Q&A-style narrative blob about "
            "neighborhoods, not a number -- most rows will have no figure at "
            "all, which is expected). Convert an explicitly stated MONTHLY "
            "figure to annual (x12) yourself; do not guess a monthly figure "
            "from neighborhood/rent narrative that states no number."
        ),
    )
    stated_living_cost_currency: _Currency | None = Field(
        default=None,
        description="The currency of stated_living_cost_amount. Null iff that field is null.",
    )


EXTRACTION_SYSTEM_PROMPT = """\
You extract admission and cost metadata for a university from a data row \
compiled from multiple sources (course listings, FAQs, prospectus text) -- \
a real, lossy rollup that often mixes several different courses' \
requirements together in one field.

Rules:
- Report a value ONLY when the row's content states it explicitly. Never \
guess or infer; leave a field null when not stated.
- If a field mixes several DIFFERENT courses' conflicting values (e.g. \
several different CGPA/classification requirements concatenated with \
semicolons), leave that field null rather than picking one of several \
conflicting values -- there is no single university-wide answer to extract.
- UK degree-classification text (e.g. "2:2", "First Class", "Upper Second") \
is NEVER a CGPA, even when a number-like classification (e.g. "2:1") \
appears -- leave min_cgpa_required null whenever only classification text \
is present, regardless of how it's phrased.
- stated_tuition_amount/stated_living_cost_amount: report the single clear \
figure and its currency ONLY if exactly one unambiguous figure exists. If \
multiple currencies or multiple different averages are given with no single \
clear figure, leave both the amount and currency null -- do not average or \
pick one yourself.
- "No scholarship flag found in N course-detail rows" or similar phrasing \
is an ABSENCE of evidence, not evidence of absence -- leave \
scholarship_available null in that case, never set it to false.
- "Not available in source data" always means null for that field, never a \
real value to report."""


async def extract_row(llm: StructuredLLM, row: dict[str, str | None]) -> ExcelImportExtraction:
    context = "\n\n".join(f"{col}:\n{row.get(col)}" for col in EXTRACTION_COLUMNS)
    return await llm.generate_structured(
        system=EXTRACTION_SYSTEM_PROMPT, user=context, schema=ExcelImportExtraction
    )


# ── deterministic currency conversion (never trust the LLM's arithmetic) ──

# One-time snapshot rates for this bootstrap import only -- NOT live-updated.
# If this import pipeline is ever re-run far in the future, refresh these
# first; a stale rate here is a flagged, accepted tradeoff for a one-off
# import, not something silently wrong in a recurring pipeline.
GBP_EXCHANGE_RATES: dict[str, float] = {
    "GBP": 1.0,
    "USD": 0.79,
    "EUR": 0.86,
    "AUD": 0.52,
    "CAD": 0.58,
}


def convert_to_gbp(amount: float | None, currency: str | None) -> int | None:
    if amount is None or currency is None:
        return None
    rate = GBP_EXCHANGE_RATES.get(currency)
    if rate is None:
        return None
    return round(amount * rate)


# ── narrative content for chunking (same insert_staging_chunks pipeline as
# real scrapes -- Sprint 8 Part B's program-tagging applies automatically) ──


def build_narrative_content(row: dict[str, str | None]) -> str:
    parts = []
    for col in NARRATIVE_COLUMNS:
        value = row.get(col)
        if _is_present(value):
            parts.append(f"## {col}\n\n{value}")
    return "\n\n".join(parts)


# Settled outcomes are the result of a real, completed attempt at this row --
# safe to skip on a future re-run without re-billing or re-processing.
# "skipped_rate_limited" is deliberately NOT settled: it means this row was
# never actually attempted to completion, so a future run must retry it.
SETTLED_OUTCOMES = frozenset({"imported", "skipped_incoherent", "skipped_no_content"})


class ImportRowResult(BaseModel):
    source_slug: str
    outcome: Literal["imported", "skipped_incoherent", "skipped_no_content", "skipped_rate_limited"]
    master_university_id: str | None = None
    concern: str | None = None  # set when outcome == skipped_incoherent
    chunks_created: int = 0
    cutover_success: bool | None = None


async def import_one_row(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    llm: StructuredLLM,
    row: dict[str, str | None],
) -> ImportRowResult:
    """A free-tier Gemini key has a real, fixed daily request ceiling (500
    RPD) -- this import needs 2 calls/row, so a full 275-row run (550 calls)
    WILL exceed it partway through in one calendar day. Rather than crashing
    the whole batch (the RetryingStructuredLLM wrapper already exhausted its
    own retries by the time LLMRateLimitError reaches here), each of the two
    real LLM call sites is caught individually and degrades this one row to
    "skipped_rate_limited" -- a real, unsettled outcome a future re-run
    (after the next daily reset) will retry, never silently dropped."""
    slug = row.get("source_slug") or "unknown-slug"

    try:
        validation = await validate_identity(llm, row)
    except LLMRateLimitError:
        return ImportRowResult(source_slug=slug, outcome="skipped_rate_limited")
    if not validation.coherent:
        return ImportRowResult(
            source_slug=slug, outcome="skipped_incoherent", concern=validation.concern
        )

    narrative = build_narrative_content(row)
    if not narrative:
        return ImportRowResult(source_slug=slug, outcome="skipped_no_content")

    try:
        extracted = await extract_row(llm, row)
    except LLMRateLimitError:
        return ImportRowResult(source_slug=slug, outcome="skipped_rate_limited")
    country = row.get("Country") if _is_present(row.get("Country")) else None
    city = row.get("City") if _is_present(row.get("City")) else None

    payload = UniversityCreate(
        university_name=row.get("University Name") or slug,
        country=country,
        city=city,
        data_source="excel_import",
        min_ielts_required=extracted.min_ielts_required,
        min_pte_required=extracted.min_pte_required,
        min_ielts_equivalent_required=extracted.min_ielts_equivalent_required,
        min_cgpa_required=extracted.min_cgpa_required,
        moi_allowed=extracted.moi_allowed,
        ielts_equivalent_allowed=extracted.ielts_equivalent_allowed,
        average_tuition_fee_annual_gbp=convert_to_gbp(
            extracted.stated_tuition_amount, extracted.stated_tuition_currency
        ),
        average_living_cost_annual_gbp=convert_to_gbp(
            extracted.stated_living_cost_amount, extracted.stated_living_cost_currency
        ),
        scholarship_available=extracted.scholarship_available,
        max_study_gap_years=extracted.max_study_gap_years,
    )
    created: UniversityRead = await universities.create_university(engine, payload)

    source = ChunkSource(source_type="excel", content=narrative, data_type=None)
    staged, _superseded = await insert_staging_chunks(
        engine, llm, created.master_university_id, [source], replace_whole_batch=True
    )
    await upsert_chunk_embeddings(settings, created.master_university_id, staged)
    report = await cutover.run_cutover(engine, settings, redis, created.master_university_id)

    return ImportRowResult(
        source_slug=slug,
        outcome="imported",
        master_university_id=created.master_university_id,
        chunks_created=len(staged),
        cutover_success=report.success,
    )
