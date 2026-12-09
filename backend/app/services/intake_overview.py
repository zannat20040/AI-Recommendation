"""Cross-university view of intakes (the "Intakes" admin page).

An intake period is a month and year (October 2027) or a term and year (Fall 2027).
Updating a period starts one auto run
for every university with an active intake in it (services/auto_update.py).
Nothing here writes course data itself.
"""

from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


class IntakePeriod(BaseModel):
    month: int | None = None
    term: str | None = None
    year: int
    universities: int
    courses: int
    intakes: int


class UniversityRunStatus(BaseModel):
    master_university_id: str
    university_name: str
    intakes: int
    run_id: int | None = None
    run_status: str | None = None
    counts: dict[str, int] = {}
    problems: list[dict[str, Any]] = []
    pages: list[dict[str, Any]] = []
    staged_chunks: int = 0


_PERIODS = text("""
    SELECT ci.intake_month AS month, ci.intake_term AS term, ci.intake_year AS year,
           COUNT(DISTINCT c.master_university_id) AS universities,
           COUNT(DISTINCT c.id) AS courses, COUNT(*) AS intakes
    FROM course_intake ci JOIN course c ON c.id = ci.course_id
    WHERE ci.status = 'active'
    GROUP BY ci.intake_month, ci.intake_term, ci.intake_year
    ORDER BY ci.intake_year, ci.intake_month NULLS LAST, ci.intake_term
""")

_UNIVERSITIES_FOR_PERIOD = text("""
    SELECT c.master_university_id AS uid, um.university_name AS name, COUNT(*) AS intakes
    FROM course_intake ci
    JOIN course c ON c.id = ci.course_id
    JOIN university_metadata um ON um.master_university_id = c.master_university_id
    WHERE ci.status = 'active'
      AND ci.intake_month IS NOT DISTINCT FROM CAST(:month AS SMALLINT)
      AND ci.intake_term IS NOT DISTINCT FROM CAST(:term AS VARCHAR)
      AND ci.intake_year = :year
    GROUP BY c.master_university_id, um.university_name
    ORDER BY um.university_name
""")

_LATEST_RUN = text("""
    SELECT id, status FROM refresh_run
    WHERE master_university_id = :uid
      AND (scope->>'month')::int IS NOT DISTINCT FROM CAST(:month AS INT)
      AND scope->>'term' IS NOT DISTINCT FROM CAST(:term AS TEXT)
      AND (scope->>'year')::int = :year
    ORDER BY id DESC LIMIT 1
""")

_COUNTS = text("""
    SELECT state, COUNT(*) AS n FROM refresh_run_item WHERE run_id = :id GROUP BY state
""")

_PROBLEMS = text("""
    SELECT url, state, error_class, error_detail FROM refresh_run_item
    WHERE run_id = :id AND state IN ('needs_paste', 'skipped')
    ORDER BY position LIMIT 20
""")

_PAGES = text("""
    SELECT url, state, error_class, error_detail, result FROM refresh_run_item
    WHERE run_id = :id ORDER BY position LIMIT 200
""")

_STAGED = text("""
    SELECT COUNT(*) FROM university_chunks
    WHERE master_university_id = :uid AND status = 'staging' AND superseded_at IS NULL
""")


def describe_page(state: str, result: dict[str, Any], error: str | None) -> str:
    """One plain sentence about what happened to a page in the run."""
    if state == "pending":
        return "waiting"
    if state == "needs_paste":
        return f"could not be read ({error or 'blocked'}): paste its text"
    if state == "skipped":
        return f"skipped ({error or 'error'})"
    if result.get("general") and not result.get("unchanged"):
        extra = int(result.get("unattached", 0))
        note = f", {extra} not matched to a course" if extra else ""
        return f"general page: {int(result.get('facts', 0))} fact(s) read{note}"
    if result.get("unchanged"):
        return "page unchanged since last time: not re-read, data kept"
    if result.get("unverifiable"):
        return "page could not be checked now: data kept"
    updated = int(result.get("intakes_updated", 0))
    if updated:
        fields = int(result.get("fields_changed", 0))
        return f"re-read: {updated} intake(s) updated, {fields} field(s) replaced"
    if result.get("intakes_created"):
        return f"re-read: {int(result['intakes_created'])} new intake(s)"
    return "re-read: nothing new, data kept"


async def list_periods(engine: AsyncEngine) -> list[IntakePeriod]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_PERIODS)).all()
    return [
        IntakePeriod(
            month=r.month,
            term=r.term,
            year=r.year,
            universities=r.universities,
            courses=r.courses,
            intakes=r.intakes,
        )
        for r in rows
    ]


async def universities_for_period(
    engine: AsyncEngine, month: int | None, year: int, term: str | None = None
) -> list[tuple[str, str, int]]:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                _UNIVERSITIES_FOR_PERIOD, {"month": month, "term": term, "year": year}
            )
        ).all()
    return [(r.uid, r.name, r.intakes) for r in rows]


async def period_status(
    engine: AsyncEngine, month: int | None, year: int, term: str | None = None
) -> list[UniversityRunStatus]:
    out: list[UniversityRunStatus] = []
    for uid, name, intakes in await universities_for_period(engine, month, year, term):
        item = UniversityRunStatus(master_university_id=uid, university_name=name, intakes=intakes)
        async with engine.connect() as conn:
            run = (
                await conn.execute(
                    _LATEST_RUN, {"uid": uid, "month": month, "term": term, "year": year}
                )
            ).one_or_none()
            item.staged_chunks = int((await conn.execute(_STAGED, {"uid": uid})).scalar() or 0)
            if run:
                item.run_id, item.run_status = int(run.id), str(run.status)
                item.counts = {
                    str(r.state): int(r.n)
                    for r in (await conn.execute(_COUNTS, {"id": run.id})).all()
                }
                item.pages = [
                    {
                        "url": r.url,
                        "state": r.state,
                        "outcome": describe_page(
                            str(r.state),
                            r.result if isinstance(r.result, dict) else {},
                            r.error_detail or r.error_class,
                        ),
                    }
                    for r in (await conn.execute(_PAGES, {"id": run.id})).all()
                ]
                item.problems = [
                    {
                        "url": r.url,
                        "state": r.state,
                        "error_class": r.error_class,
                        "error_detail": r.error_detail,
                    }
                    for r in (await conn.execute(_PROBLEMS, {"id": run.id})).all()
                ]
        out.append(item)
    return out
