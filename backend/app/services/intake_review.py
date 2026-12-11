"""What a person should look at before publishing one intake period.

Read only. Each intake gets plain-English notes: what is empty, what came from a
general page, what the checks removed, and whether its course page is gone.
"""

from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import intake_overview
from app.services.courses import normalize_text

FIELD_LABELS = {
    "academic_requirement": "Academic requirement",
    "english_requirement": "English requirement",
    "country_specific_requirement": "Country-specific requirement",
    "additional_requirements": "Additional requirements",
    "fees": "Fees",
    "key_dates": "Key dates",
    "university_accommodation": "University accommodation",
    "private_accommodation": "Private accommodation",
    "required_documents": "Required documents",
    "scholarships": "Scholarships",
}
_ISSUE_TEXT = {
    "no_supporting_quote": "left out: the AI could not show it on the page",
    "number_not_on_page": "left out: a number was not on the page",
    "scholarship_not_on_page": "left out: the scholarship name was not on the page",
    "home_fee_only": "left out: the page gave only the UK student fee",
    "fee_year_mismatch": "left out: the fee was for another year",
    "fee_audience_unclear": "check: the page does not say if it is the international fee",
    "fee_quote_not_exact": "check: compare the fee amounts with the page",
}


class ReviewIntake(BaseModel):
    course_id: int
    intake_id: int
    course_name: str
    degree_level: str
    notes: list[str]


class ReviewFact(BaseModel):
    field: str
    text: str
    url: str


class UniversityReview(BaseModel):
    master_university_id: str
    university_name: str
    ready: int = 0  # intakes with nothing to look at
    intakes: list[ReviewIntake] = Field(default_factory=list)
    unattached: list[ReviewFact] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    pending_requirements: int = 0


_INTAKES = text("""
    SELECT c.id AS course_id, ci.id AS intake_id, c.course_name, c.degree_level,
           c.needs_review, ci.data, ci.field_provenance,
           EXISTS (SELECT 1 FROM course_source s
                   WHERE s.course_id = c.id AND s.url LIKE 'http%')
           AND NOT EXISTS (SELECT 1 FROM course_source s
                   WHERE s.course_id = c.id AND s.url LIKE 'http%' AND s.state != 'gone')
           AS page_gone
    FROM course_intake ci JOIN course c ON c.id = ci.course_id
    WHERE c.master_university_id = :uid AND ci.status = 'active'
      AND ci.intake_month IS NOT DISTINCT FROM CAST(:month AS SMALLINT)
      AND ci.intake_term IS NOT DISTINCT FROM CAST(:term AS VARCHAR)
      AND ci.intake_year = :year
    ORDER BY c.course_name, c.id
""")
_LATEST_RUN = text(
    "SELECT id, result FROM refresh_run WHERE master_university_id = :uid "
    "ORDER BY id DESC LIMIT 1"
)
_ITEMS = text("SELECT state, result FROM refresh_run_item WHERE run_id = :id")
_UNATTACHED = text("""
    SELECT field, content, url FROM general_fact
    WHERE master_university_id = :uid AND NOT attached ORDER BY url, id LIMIT 50
""")
_PENDING_REQUIREMENTS = text(
    "SELECT COUNT(*) FROM university_metadata_staging WHERE master_university_id = :uid "
    "AND field_name IS NOT NULL AND applied_at IS NULL AND superseded_at IS NULL"
)


def intake_notes(
    data: dict[str, Any],
    provenance: dict[str, Any],
    *,
    new_course: bool,
    page_gone: bool,
    issues: list[dict[str, Any]],
) -> list[str]:
    notes: list[str] = []
    if page_gone:
        notes.append("The course page is no longer on the website. Is the course still offered?")
    if new_course:
        notes.append("New course created by the AI: check the name and degree.")
    empty = [
        label
        for field, label in FIELD_LABELS.items()
        if not data.get(field) and not (field == "scholarships" and data.get("no_scholarship"))
    ]
    if empty:
        notes.append(f"Empty: {', '.join(empty)}")
    joined = [
        label
        for field, label in FIELD_LABELS.items()
        if (provenance.get(field) or {}).get("source") == "combined"
    ]
    if joined:
        notes.append(f"Added from general pages, please check: {', '.join(joined)}")
    for issue in issues:
        label = FIELD_LABELS.get(str(issue.get("field")))
        meaning = _ISSUE_TEXT.get(str(issue.get("code")))
        if label and meaning and f"{label} {meaning}" not in notes:
            notes.append(f"{label} {meaning}")
    return notes


def _issues_for(
    items: list[dict[str, Any]],
    course_name: str,
    month: int | None,
    year: int,
    term: str | None = None,
) -> list[dict[str, Any]]:
    wanted = normalize_text(course_name)
    own = f"{month:02d}/{year}" if month is not None else f"{term} {year}"
    labels = {own, "shared"}
    found = [
        issue
        for result in items
        for issue in result.get("issues", [])
        if normalize_text(str(issue.get("course", ""))) == wanted and issue.get("intake") in labels
    ]
    return found


async def review(
    engine: AsyncEngine, month: int | None, year: int, term: str | None = None
) -> list[UniversityReview]:
    out: list[UniversityReview] = []
    for uid, name, _count in await intake_overview.universities_for_period(
        engine, month, year, term
    ):
        entry = UniversityReview(master_university_id=uid, university_name=name)
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    _INTAKES, {"uid": uid, "month": month, "term": term, "year": year}
                )
            ).all()
            run = (await conn.execute(_LATEST_RUN, {"uid": uid})).first()
            items = (await conn.execute(_ITEMS, {"id": run.id})).all() if run else []
            facts = (await conn.execute(_UNATTACHED, {"uid": uid})).all()
            entry.pending_requirements = int(
                (await conn.execute(_PENDING_REQUIREMENTS, {"uid": uid})).scalar() or 0
            )
        results = [i.result or {} for i in items]
        for row in rows:
            notes = intake_notes(
                row.data or {},
                row.field_provenance or {},
                new_course=row.needs_review,
                page_gone=row.page_gone,
                issues=_issues_for(results, row.course_name, month, year, term),
            )
            if not notes:
                entry.ready += 1
                continue
            entry.intakes.append(
                ReviewIntake(
                    course_id=row.course_id,
                    intake_id=row.intake_id,
                    course_name=row.course_name,
                    degree_level=row.degree_level,
                    notes=notes,
                )
            )
        entry.unattached = [
            ReviewFact(
                field=FIELD_LABELS.get(f.field, f.field),
                text=str(f.content.get("text") or f.content.get("name") or ""),
                url=f.url,
            )
            for f in facts
        ]
        if run:
            result = run.result or {}
            if result.get("discovery_error"):
                entry.notes.append(f"New pages were not searched: {result['discovery_error']}")
            if result.get("pages_left_out"):
                entry.notes.append(
                    f"{result['pages_left_out']} fees/admissions/scholarship pages were not read "
                    "this time (a run reads at most a set number of them); run the update again."
                )
            if result.get("push_errors"):
                entry.notes.append(f"{len(result['push_errors'])} intake(s) could not be staged.")
            # a page dropped for having no important keyword is by design, not a failure
            stuck = sum(
                1
                for i in items
                if i.state == "needs_paste"
                or (i.state == "skipped" and i.error_class != "not_relevant")
            )
            if stuck:
                entry.notes.append(f"{stuck} page(s) could not be read: paste their text.")
        out.append(entry)
    return out
