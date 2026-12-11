"""Facts from a university's general pages (fees, scholarships, accommodation,
admissions...) and how they join each course intake.

read:    AI lists the facts on one page and says who each one applies to
check:   code keeps a fact only if its quote and numbers are really on the page
store:   general_fact rows, replaced every time the page is read again
compose: course intake field = what the course page said + matching general facts

The course page's own value is kept in field_provenance[field]["base"], so
composing again never doubles a line, and a fact removed from its page disappears.
A fact that names a course we cannot match is stored unattached and shown for
review; it is never attached on a guess.
"""

import json
import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import courses
from app.services.course_extraction import (
    fee_year_conflict,
    is_fund_total,
    numbers_in,
    without_event_sentences,
)
from app.services.courses import (
    INTAKE_TERMS,
    IntakeData,
    IntakeScholarship,
    canonical_degree_class,
    normalize_text,
    only_past_academic_years,
    period_is_past,
)
from app.services.llm import StructuredLLM

GENERAL_CATEGORIES = ("fees", "scholarship", "accommodation", "admissions", "general")
MAX_PAGE_CHARS = 60_000
MAX_FACTS_PER_PAGE = 60
MAX_COURSES_IN_PROMPT = 800
_MAX_FIELD_CHARS = 4000

TEXT_FIELDS = (
    "academic_requirement",
    "english_requirement",
    "country_specific_requirement",
    "additional_requirements",
    "fees",
    "key_dates",
    "university_accommodation",
    "private_accommodation",
)
# a general entry requirement must never sit beside the course's own, different one
_COURSE_VALUE_WINS = ("academic_requirement", "english_requirement")

FactField = Literal[
    "academic_requirement",
    "english_requirement",
    "country_specific_requirement",
    "additional_requirements",
    "fees",
    "key_dates",
    "university_accommodation",
    "private_accommodation",
    "required_documents",
    "scholarships",
    "start_terms",
]


class GeneralFact(BaseModel):
    field: FactField
    text: str
    quote: str
    degree: Literal["any", "undergraduate", "postgraduate"] = "any"
    intake_month: int | None = None
    intake_year: int | None = None
    term: str | None = None
    names_courses: bool = False
    course_numbers: list[int] = Field(default_factory=list)
    audience: Literal["international", "home", "both", "unknown"] = "unknown"
    scholarship_name: str | None = None
    scholarship_amount: str | None = None
    scholarship_deadline: str | None = None


class GeneralExtraction(BaseModel):
    facts: list[GeneralFact] = Field(default_factory=list)


class Fact(BaseModel):
    """A checked fact, as stored."""

    url: str
    field: str
    content: dict[str, Any]
    quote: str
    degree: str = "any"
    intake_month: int | None = None
    intake_year: int | None = None
    course_ids: list[int] = Field(default_factory=list)
    attached: bool = True


class CourseRef(BaseModel):
    id: int
    course_name: str
    degree_level: str
    campus: str = ""


SYSTEM_PROMPT = """You read ONE general page of a university website (fees, scholarships,
accommodation, admissions, international students, key dates) and list the facts an
international applicant needs. You are given the university's courses as a numbered list.

Rules:
- One fact per entry. `field` says which part of the course record it belongs to.
- `text`: the fact in short plain sentences. Only what the page says; never add or estimate.
- `quote`: the exact words from the page that support it.
- Who it applies to:
  * only some named courses -> names_courses=true and course_numbers from the list. If a
    named course is not in the list, names_courses=true with course_numbers empty.
  * every undergraduate or every postgraduate course -> degree.
  * every course -> degree="any", names_courses=false.
- intake_month / intake_year only when the page limits the fact to that intake.
- audience: "home" for UK/home students only, "international" for overseas students.
- field="scholarships": give scholarship_name exactly as written, plus amount and
  deadline (YYYY-MM-DD) if stated.
- field="scholarships" is ONE named award a student can apply for or be given. Never the total
  size of a fund ("3.3 million available"), statistics, or general "financial support".
- field="key_dates": deadlines and course dates only; not open days, campus tours or webinars.
- field="required_documents": one document per entry, named as on the page.
- field="start_terms": one entry per term the page says students can start in (fall, winter,
  spring or summer), with `term` and `intake_year`; only a term and year the page states, never
  one worked out from a deadline or from another term.
- Skip marketing text, news, history and anything about staff or research.
"""


async def list_course_refs(engine: AsyncEngine, university_id: str) -> list[CourseRef]:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, course_name, degree_level, campus FROM course "
                    "WHERE master_university_id = :uid ORDER BY course_name, id"
                ),
                {"uid": university_id},
            )
        ).all()
    return [CourseRef(id=r[0], course_name=r[1], degree_level=r[2], campus=r[3]) for r in rows]


async def extract_general(
    llm: StructuredLLM,
    *,
    university_name: str,
    page_url: str,
    page_text: str,
    course_refs: list[CourseRef],
) -> GeneralExtraction:
    listing = "\n".join(
        f"{n}. {c.course_name} ({c.degree_level}{', ' + c.campus if c.campus else ''})"
        for n, c in enumerate(course_refs[:MAX_COURSES_IN_PROMPT], start=1)
    )
    return await llm.generate_structured(
        system=SYSTEM_PROMPT,
        user=(
            f"University: {university_name}\nPage URL: {page_url}\n\n"
            f"Courses:\n{listing or '(none yet)'}\n\nPage text:\n{page_text[:MAX_PAGE_CHARS]}"
        ),
        schema=GeneralExtraction,
    )


def _iso(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


_PRE_SESSIONAL = re.compile("pre[ -]?sessional", re.IGNORECASE)


def verify_general(
    page_url: str, page_text: str, extraction: GeneralExtraction, course_refs: list[CourseRef]
) -> list[Fact]:
    """Drops anything the page does not support. Never raises on bad model output."""
    page_flat = normalize_text(page_text)
    page_numbers = numbers_in(page_text)
    listed = course_refs[:MAX_COURSES_IN_PROMPT]
    kept: list[Fact] = []
    for raw in extraction.facts[:MAX_FACTS_PER_PAGE]:
        value = raw.text.strip()
        if not value or raw.audience == "home":
            continue
        if not raw.quote.strip() or normalize_text(raw.quote) not in page_flat:
            continue
        if not numbers_in(value) <= page_numbers:
            continue
        # a pre-sessional English course has lower scores than the degree itself
        if raw.field == "english_requirement" and _PRE_SESSIONAL.search(f"{value} {raw.quote}"):
            continue
        if raw.field == "key_dates":
            value = without_event_sentences(value)
            if not value:
                continue
        if only_past_academic_years(f"{value} {raw.quote}"):
            continue  # last year's fees/dates: only current and upcoming are wanted
        content: dict[str, Any] = {"text": value}
        if raw.field == "start_terms":
            term = (raw.term or "").strip().lower()
            year = raw.intake_year
            if term not in INTAKE_TERMS or not year or not 2000 <= year <= 2100:
                continue
            if not re.search(rf"\b{term}\b", page_text, re.IGNORECASE):
                continue
            if str(year) not in page_text:
                continue
            if period_is_past(None, term, year):
                continue
            content = {"text": f"{term.capitalize()} {year}", "term": term, "year": year}
        if raw.field == "required_documents":
            if normalize_text(value) not in page_flat:
                continue
        if raw.field == "scholarships":
            name = (raw.scholarship_name or "").strip()
            if not name or normalize_text(name) not in page_flat:
                continue
            amount = (raw.scholarship_amount or "").strip() or None
            if amount and not numbers_in(amount) <= page_numbers:
                continue
            if is_fund_total(amount, name):
                continue
            content = {
                "name": name,
                "amount": amount,
                "eligibility": value,
                "deadline": _iso(raw.scholarship_deadline),
            }
        ids = sorted({listed[n - 1].id for n in raw.course_numbers if 0 < n <= len(listed)})
        names_courses = raw.names_courses or bool(raw.course_numbers)
        month = raw.intake_month if raw.intake_month and 1 <= raw.intake_month <= 12 else None
        year = raw.intake_year if raw.intake_year and 2000 <= raw.intake_year <= 2100 else None
        kept.append(
            Fact(
                url=page_url,
                field=raw.field,
                content=content,
                quote=raw.quote.strip()[:500],
                degree=raw.degree,
                intake_month=month,
                intake_year=year,
                course_ids=ids,
                attached=bool(ids) or not names_courses,
            )
        )
    return kept


# ── storage ───────────────────────────────────────────────────────────

_DELETE_PAGE = text(
    "DELETE FROM general_fact WHERE master_university_id = :uid AND normalized_url = :norm"
)
_INSERT_FACT = text("""
    INSERT INTO general_fact (master_university_id, url, normalized_url, field, content,
        quote, degree, intake_month, intake_year, course_ids, attached)
    VALUES (:uid, :url, :norm, :field, CAST(:content AS JSONB), :quote, :degree,
        :intake_month, :intake_year, CAST(:course_ids AS JSONB), :attached)
""")
_SELECT_FACTS = text("""
    SELECT url, field, content, quote, degree, intake_month, intake_year, course_ids, attached
    FROM general_fact WHERE master_university_id = :uid ORDER BY normalized_url, id
""")


async def replace_page_facts(
    engine: AsyncEngine, university_id: str, normalized_url: str, facts: list[Fact]
) -> None:
    """The page's old facts go, the ones just read come in (empty = page removed)."""
    async with engine.begin() as conn:
        await conn.execute(_DELETE_PAGE, {"uid": university_id, "norm": normalized_url})
        for fact in facts:
            await conn.execute(
                _INSERT_FACT,
                {
                    **fact.model_dump(exclude={"content", "course_ids"}),
                    "uid": university_id,
                    "norm": normalized_url,
                    "content": json.dumps(fact.content),
                    "course_ids": json.dumps(fact.course_ids),
                },
            )


async def list_facts(engine: AsyncEngine, university_id: str) -> list[Fact]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_FACTS, {"uid": university_id})).all()
    return [Fact.model_validate(dict(r._mapping)) for r in rows]


# ── composing ─────────────────────────────────────────────────────────


def applies(
    fact: Fact,
    course_id: int,
    degree_level: str,
    month: int | None,
    year: int,
    term: str | None = None,
) -> bool:
    if not fact.attached:
        return False
    if fact.course_ids and course_id not in fact.course_ids:
        return False
    if fact.degree != "any" and fact.degree != canonical_degree_class(degree_level):
        return False
    if fact.intake_month and fact.intake_month != month:
        return False
    if fact.intake_year and fact.intake_year != year:
        return False
    if fact.field == "fees" and fee_year_conflict(fact.quote, year, month, term):
        return False
    return True


def _specificity(fact: Fact) -> int:
    if fact.course_ids:
        return 0
    return 1 if fact.degree != "any" or fact.intake_month or fact.intake_year else 2


class Composed(BaseModel):
    data: IntakeData
    # field -> {"base": course page value, "urls": [...]} for fields holding general facts
    combined: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # fields that held general facts before and hold none now
    reverted: list[str] = Field(default_factory=list)


def compose(data: IntakeData, provenance: dict[str, Any], facts: list[Fact]) -> Composed:
    """`facts` are the ones that apply to this intake. Pure, and safe to repeat."""
    out = data.model_dump(mode="json")
    result = Composed(data=data)
    ordered = sorted(facts, key=_specificity)
    for field in (*TEXT_FIELDS, "required_documents", "scholarships"):
        entry = provenance.get(field) or {}
        if entry.get("locked") or (field == "scholarships" and data.no_scholarship):
            continue
        was_combined = entry.get("source") == "combined"
        base = entry.get("base") if was_combined else out[field]
        mine = [f for f in ordered if f.field == field]
        urls: list[str] = []
        value: Any
        if field == "scholarships":
            value = list(base or [])
            seen = {normalize_text(s["name"]) for s in value}
            for fact in mine:
                key = normalize_text(fact.content["name"])
                if key not in seen:
                    seen.add(key)
                    value.append(IntakeScholarship(**fact.content).model_dump(mode="json"))
                    urls.append(fact.url)
        elif field == "required_documents":
            value = list(base or [])
            seen = {normalize_text(d) for d in value}
            for fact in mine:
                key = normalize_text(fact.content["text"])
                if key not in seen:
                    seen.add(key)
                    value.append(fact.content["text"])
                    urls.append(fact.url)
        else:
            if field in _COURSE_VALUE_WINS and base:
                mine = [f for f in mine if f.course_ids]
            parts = [base] if base else []
            known = normalize_text(base or "")
            for fact in mine:
                line = fact.content["text"]
                if only_past_academic_years(line):
                    continue  # last year's figures are never shown
                key = normalize_text(line)
                if key in known or len("\n".join([*parts, line])) > _MAX_FIELD_CHARS:
                    continue
                parts.append(line)
                known = f"{known} {key}"
                urls.append(fact.url)
            value = "\n".join(parts) or None
        if urls:
            out[field] = value
            result.combined[field] = {"base": base, "urls": sorted(set(urls))}
        elif was_combined:
            out[field] = value
            result.reverted.append(field)
    result.data = IntakeData.model_validate(out)
    return result


_COURSES_WITHOUT_INTAKE = text("""
    SELECT c.id, c.degree_level FROM course c
    WHERE c.master_university_id = :uid
      AND NOT EXISTS (SELECT 1 FROM course_intake ci WHERE ci.course_id = c.id)
    ORDER BY c.id
""")


def terms_for_course(facts: list[Fact], course_id: int, degree_level: str) -> list[tuple[str, int]]:
    """The (term, year) starts the university's pages state for this course."""
    found: set[tuple[str, int]] = set()
    for fact in facts:
        if fact.field != "start_terms" or not fact.attached:
            continue
        if fact.course_ids and course_id not in fact.course_ids:
            continue
        if fact.degree != "any" and fact.degree != canonical_degree_class(degree_level):
            continue
        term, year = str(fact.content["term"]), int(fact.content["year"])
        if not period_is_past(None, term, year):
            found.add((term, year))
    return sorted(found, key=lambda t: (t[1], INTAKE_TERMS.index(t[0])))


_FACT_ROWS = text(
    "SELECT id, field, content, quote FROM general_fact WHERE master_university_id = :uid"
)


async def drop_past_facts(engine: AsyncEngine, university_id: str) -> int:
    """Deletes stored facts about periods that are over: a text naming only earlier academic
    years, or a start term that has already begun. Returns how many were removed."""
    async with engine.connect() as conn:
        rows = (await conn.execute(_FACT_ROWS, {"uid": university_id})).all()
    stale: list[int] = []
    for fact_id, field, raw_content, quote in rows:
        content = json.loads(raw_content) if isinstance(raw_content, str) else dict(raw_content)
        shown = f"{content.get('text') or ''} {content.get('eligibility') or ''} {quote or ''}"
        past_term = (
            field == "start_terms"
            and content.get("term")
            and content.get("year")
            and period_is_past(None, str(content["term"]), int(content["year"]))
        )
        if past_term or only_past_academic_years(shown):
            stale.append(int(fact_id))
    if stale:
        async with engine.begin() as conn:
            await conn.execute(_DELETE_FACTS_BY_ID, {"ids": stale, "uid": university_id})
    return len(stale)


_DELETE_FACTS_BY_ID = text(
    "DELETE FROM general_fact WHERE master_university_id = :uid AND id = ANY(:ids)"
)


async def add_university_terms(
    engine: AsyncEngine, university_id: str, *, actor: str | None = None
) -> list[int]:
    """A course whose own page named no month and no term gets the terms its
    university states (Fall 2027...). A course that already has any intake is
    left alone: its own intake always wins. Returns the intakes created."""
    facts = await list_facts(engine, university_id)
    if not any(f.field == "start_terms" for f in facts):
        return []
    async with engine.connect() as conn:
        rows = (await conn.execute(_COURSES_WITHOUT_INTAKE, {"uid": university_id})).all()
    created: list[int] = []
    for row in rows:
        for term, year in terms_for_course(facts, row.id, row.degree_level):
            try:
                intake = await courses.create_intake(
                    engine,
                    university_id,
                    row.id,
                    courses.IntakeCreate(intake_term=term, intake_year=year),  # type: ignore[arg-type]
                    source="scrape",
                    actor=actor,
                )
            except courses.IntakeAlreadyExistsError:
                continue
            created.append(intake.id)
    return created


_ACTIVE_INTAKES = text("""
    SELECT ci.id, c.id AS course_id, c.degree_level, ci.intake_month, ci.intake_term,
           ci.intake_year
    FROM course_intake ci JOIN course c ON c.id = ci.course_id
    WHERE c.master_university_id = :uid AND ci.status = 'active' ORDER BY ci.id
""")


async def combine_for_university(
    engine: AsyncEngine, university_id: str, *, actor: str | None = None
) -> list[int]:
    """Puts the stored facts into every active intake. Returns the changed ones."""
    facts = await list_facts(engine, university_id)
    async with engine.connect() as conn:
        rows = (await conn.execute(_ACTIVE_INTAKES, {"uid": university_id})).all()
    changed: list[int] = []
    for row in rows:
        intake = await courses.get_intake(engine, row.id)
        mine = [
            f
            for f in facts
            if applies(
                f,
                row.course_id,
                row.degree_level,
                row.intake_month,
                row.intake_year,
                row.intake_term,
            )
        ]
        composed = compose(intake.data, intake.field_provenance, mine)
        if composed.data == intake.data:
            continue
        await courses.update_intake_data(
            engine,
            row.id,
            composed.data,
            source="scrape",
            actor=actor,
            field_sources={field: "combined" for field in composed.combined},
            provenance_extra=composed.combined,
        )
        changed.append(row.id)
    return changed
