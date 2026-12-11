"""The one-click update of a university: the steps around the page-by-page run.

prepare:        look at the sitemap again, take in new course and general pages
read_general:   one general page -> checked facts (services/general_info.py)
join_and_push:  facts into the course intakes -> PDFs for the staging scrape

Everything ends in staging. Nothing here cuts over or edits a live field.
"""

import json
import logging
from typing import Any

from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import (
    course_discovery,
    courses,
    general_info,
    intake_push,
    requirements_rollup,
)
from app.services.llm import LLMRateLimitError, StructuredLLM
from app.services.page_fetch import PageFetcher

logger = logging.getLogger(__name__)

MAX_GENERAL_PAGES = 300
MAX_COURSE_PAGES = 1900

# the setup screen looks at the sitemap just before starting; do not pay for it twice
_LOOKED_RECENTLY = text("""
    SELECT 1 FROM discovered_url WHERE master_university_id = :uid
      AND last_seen_at > CURRENT_TIMESTAMP - INTERVAL '1 hour' LIMIT 1
""")
_ACCEPT_NEW = text("""
    UPDATE discovered_url SET state = 'accepted'
    WHERE master_university_id = :uid AND state = 'new' AND category = ANY(:categories)
""")
# pages of known courses first, then newly found course pages
_COURSE_PAGES = text("""
    SELECT url, normalized_url FROM (
        SELECT DISTINCT ON (normalized_url) url, normalized_url, known FROM (
            SELECT cs.url, cs.normalized_url, 0 AS known
            FROM course_source cs JOIN course c ON c.id = cs.course_id
            WHERE c.master_university_id = :uid AND cs.state != 'gone' AND cs.url LIKE 'http%'
            UNION ALL
            SELECT url, normalized_url, 1 FROM discovered_url
            WHERE master_university_id = :uid AND state = 'accepted'
              AND category = 'course_detail'
        ) AS found ORDER BY normalized_url, known
    ) AS pages ORDER BY known, normalized_url
""")
_GENERAL_PAGES = text("""
    SELECT url, normalized_url FROM discovered_url d
    WHERE master_university_id = :uid AND state = 'accepted' AND category = ANY(:categories)
      AND NOT EXISTS (
            SELECT 1 FROM course_source cs JOIN course c ON c.id = cs.course_id
            WHERE c.master_university_id = :uid AND cs.normalized_url = d.normalized_url)
    ORDER BY array_position(CAST(:categories AS VARCHAR[]), category),
             length(normalized_url), normalized_url
""")
_IS_GENERAL = text("""
    SELECT 1 FROM discovered_url d
    WHERE d.master_university_id = :uid AND d.normalized_url = :norm
      AND d.category = ANY(:categories)
      AND NOT EXISTS (
            SELECT 1 FROM course_source cs JOIN course c ON c.id = cs.course_id
            WHERE c.master_university_id = :uid AND cs.normalized_url = :norm)
""")
_GENERAL_UNCHANGED = text("""
    SELECT 1 FROM discovered_url d
    WHERE d.master_university_id = :uid AND d.normalized_url = :norm
      AND d.content_hash = :hash AND d.last_ingested_at IS NOT NULL
      AND NOT EXISTS (
            SELECT 1 FROM general_fact f
            WHERE f.master_university_id = :uid AND f.normalized_url = :norm
              AND NOT f.attached)
""")
_MARK_READ = text(
    "UPDATE discovered_url SET last_ingested_at = CURRENT_TIMESTAMP, content_hash = :hash "
    "WHERE master_university_id = :uid AND normalized_url = :norm"
)
_HAS_COURSE_PAGE = text("""
    SELECT 1 FROM course_source cs JOIN course c ON c.id = cs.course_id
    WHERE c.master_university_id = :uid AND cs.state != 'gone' AND cs.url LIKE 'http%' LIMIT 1
""")
_ACTIVE_INTAKES = text("""
    SELECT ci.id FROM course_intake ci JOIN course c ON c.id = ci.course_id
    WHERE c.master_university_id = :uid AND ci.status = 'active' ORDER BY ci.id
""")


async def can_update(engine: AsyncEngine, university_id: str) -> bool:
    """Is there anything to start from: a website, or a known course page?"""
    try:
        await course_discovery.resolve_base_url(engine, university_id, None)
        return True
    except course_discovery.NoBaseUrlError:
        async with engine.connect() as conn:
            return bool((await conn.execute(_HAS_COURSE_PAGE, {"uid": university_id})).scalar())


async def prepare(
    engine: AsyncEngine, fetcher: PageFetcher, llm: StructuredLLM, university_id: str
) -> tuple[list[tuple[str, str]], dict[str, Any]]:
    """Returns the pages to read (course pages first) and notes for the run.
    A failed sitemap read is noted and the known pages are still updated.
    LLMRateLimitError propagates: the run pauses and prepares again later."""
    notes: dict[str, Any] = {"prepared": True}
    async with engine.connect() as conn:
        recent = bool((await conn.execute(_LOOKED_RECENTLY, {"uid": university_id})).scalar())
    try:
        if not recent:
            base = await course_discovery.resolve_base_url(engine, university_id, None)
            report = await course_discovery.discover(engine, fetcher, university_id, base)
            notes["new_links"] = report.new
            notes["removed_links"] = report.gone
            if not report.sitemap_found:
                notes["discovery_error"] = "no sitemap found on the website"
    except course_discovery.NoBaseUrlError:
        notes["discovery_error"] = "no official website saved for this university"
    except LLMRateLimitError:
        raise
    except Exception as exc:  # noqa: BLE001 - known pages are still worth updating
        logger.exception("discovery failed for %s", university_id)
        notes["discovery_error"] = f"{type(exc).__name__}: {exc}"[:300]

    general = list(general_info.GENERAL_CATEGORIES)
    async with engine.begin() as conn:
        await conn.execute(
            _ACCEPT_NEW, {"uid": university_id, "categories": ["course_detail", *general]}
        )
        course_pages = (await conn.execute(_COURSE_PAGES, {"uid": university_id})).all()
        general_pages = (
            await conn.execute(_GENERAL_PAGES, {"uid": university_id, "categories": general})
        ).all()
    taken_courses = course_pages[:MAX_COURSE_PAGES]
    taken_general = general_pages[:MAX_GENERAL_PAGES]
    notes["course_pages"] = len(taken_courses)
    notes["general_pages"] = len(taken_general)
    left_out = len(course_pages) - len(taken_courses) + len(general_pages) - len(taken_general)
    if left_out:
        notes["pages_left_out"] = left_out
    return [(r[0], r[1]) for r in [*taken_courses, *taken_general]], notes


async def is_general_page(engine: AsyncEngine, university_id: str, normalized_url: str) -> bool:
    async with engine.connect() as conn:
        return bool(
            (
                await conn.execute(
                    _IS_GENERAL,
                    {
                        "uid": university_id,
                        "norm": normalized_url,
                        "categories": list(general_info.GENERAL_CATEGORIES),
                    },
                )
            ).scalar()
        )


async def general_page_unchanged(
    engine: AsyncEngine, university_id: str, normalized_url: str, page_hash: str
) -> bool:
    async with engine.connect() as conn:
        return bool(
            (
                await conn.execute(
                    _GENERAL_UNCHANGED,
                    {"uid": university_id, "norm": normalized_url, "hash": page_hash},
                )
            ).scalar()
        )


async def read_general(
    engine: AsyncEngine,
    llm: StructuredLLM,
    university_id: str,
    university_name: str,
    url: str,
    normalized_url: str,
    page_text: str,
    page_hash: str,
) -> dict[str, Any]:
    """Raises LLMOutputError / LLMRateLimitError; the stored facts then stay as they were."""
    refs = await general_info.list_course_refs(engine, university_id)
    extraction = await general_info.extract_general(
        llm,
        university_name=university_name,
        page_url=url,
        page_text=page_text,
        course_refs=refs,
    )
    facts = general_info.verify_general(url, page_text, extraction, refs)
    await general_info.replace_page_facts(engine, university_id, normalized_url, facts)
    async with engine.begin() as conn:
        await conn.execute(
            _MARK_READ, {"uid": university_id, "norm": normalized_url, "hash": page_hash}
        )
    return {
        "general": True,
        "facts": sum(1 for f in facts if f.attached),
        "unattached": sum(1 for f in facts if not f.attached),
    }


class JoinResult(BaseModel):
    pdf_ids: list[str] = Field(default_factory=list)
    intakes_joined: int = 0
    push_errors: list[str] = Field(default_factory=list)


_ALL_INTAKES = text("""
    SELECT ci.id, ci.course_id, ci.intake_month, ci.intake_term, ci.intake_year
    FROM course_intake ci JOIN course c ON c.id = ci.course_id
    WHERE c.master_university_id = :uid ORDER BY ci.id
""")


async def retire_past(
    engine: AsyncEngine, settings: Settings, redis: Redis, university_id: str
) -> int:
    """Only current and upcoming intakes are wanted: an intake whose period has already
    started is deleted (its PDF source is flagged in Pinecone first, then the row goes,
    see intake_push.delete_intake). Returns how many were removed."""
    async with engine.connect() as conn:
        rows = (await conn.execute(_ALL_INTAKES, {"uid": university_id})).all()
    removed = 0
    for intake_id, course_id, month, term, year in rows:
        if not courses.period_is_past(month, term, year):
            continue
        try:
            await intake_push.delete_intake(
                engine, settings, redis, university_id, course_id, intake_id
            )
            removed += 1
        except Exception:  # noqa: BLE001 - one stuck intake must not stop the rest
            logger.exception("could not remove past intake %s", intake_id)
    return removed


async def join_and_push(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    llm: StructuredLLM,
    university_id: str,
    *,
    push_all_pending: bool,
) -> JoinResult:
    """push_all_pending also picks up intakes left unpushed by an interrupted run."""
    await general_info.drop_past_facts(engine, university_id)
    await retire_past(engine, settings, redis, university_id)
    from_terms = await general_info.add_university_terms(engine, university_id)
    changed = await general_info.combine_for_university(engine, university_id)
    result = JoinResult(intakes_joined=len(changed))
    ids = list(dict.fromkeys([*changed, *from_terms]))
    if push_all_pending:
        async with engine.connect() as conn:
            ids = [
                int(r[0])
                for r in (await conn.execute(_ACTIVE_INTAKES, {"uid": university_id})).all()
            ]
    for intake_id in ids:
        intake = await courses.get_intake(engine, intake_id)
        if intake.status != "active" or not intake.needs_push:
            continue
        try:
            pushed = await intake_push.push_intake(
                engine,
                settings,
                redis,
                university_id,
                intake.course_id,
                intake_id,
                enqueue=False,
            )
            result.pdf_ids.append(pushed.pdf_id)
        except Exception as exc:  # noqa: BLE001 - one intake must not stop the rest
            logger.exception("push of intake %s failed", intake_id)
            result.push_errors.append(f"intake {intake_id}: {type(exc).__name__}")
    if changed:
        try:
            datas = [
                (await courses.get_intake(engine, i)).data.model_dump(mode="json") for i in changed
            ]
            await requirements_rollup.stage_for_intakes(engine, llm, university_id, datas)
        except Exception:  # noqa: BLE001 - proposals are extra; the intakes are already saved
            logger.exception("requirements rollup failed for %s", university_id)
    return result


# ── lost scrapes ──────────────────────────────────────────────────────

# an intake PDF with no chunk made since it was written: its scrape was busy,
# crashed or restarted. Database state only, so nothing has to remember it.
_UNSCRAPED = text("""
    SELECT c.master_university_id, p.pdf_id, CAST(p.uploaded_at AS VARCHAR)
    FROM course_intake ci
    JOIN course c ON c.id = ci.course_id
    JOIN university_pdf_sources p ON p.pdf_id = ci.pushed_pdf_source_id
    WHERE ci.status = 'active' AND p.status = 'active'
      AND p.uploaded_at < CURRENT_TIMESTAMP - INTERVAL '15 minutes'
      AND p.uploaded_at > CURRENT_TIMESTAMP - INTERVAL '2 days'
      AND NOT EXISTS (
            SELECT 1 FROM university_chunks u
            WHERE u.pdf_id = p.pdf_id AND u.created_at >= p.uploaded_at)
      AND NOT EXISTS (
            SELECT 1 FROM refresh_run r
            WHERE r.master_university_id = c.master_university_id
              AND r.status IN ('queued', 'running', 'paused'))
    ORDER BY c.master_university_id, p.pdf_id
""")
MAX_RESCRAPES = 3


async def rescrape_lost(engine: AsyncEngine, redis: Redis) -> dict[str, list[str]]:
    """Starts the scrape again for such PDFs, at most MAX_RESCRAPES times each."""
    async with engine.connect() as conn:
        rows = (await conn.execute(_UNSCRAPED)).all()
    by_university: dict[str, list[tuple[str, str]]] = {}
    for uid, pdf_id, uploaded in rows:
        by_university.setdefault(uid, []).append((pdf_id, uploaded))
    started: dict[str, list[str]] = {}
    for uid, pdfs in by_university.items():
        keys = {pdf_id: f"intake_rescrape:{pdf_id}:{uploaded}" for pdf_id, uploaded in pdfs}
        due = [p for p, k in keys.items() if int(await redis.get(k) or 0) < MAX_RESCRAPES]
        if not due:
            continue
        state, _ = await intake_push.enqueue_scrape_many(redis, uid, due)
        if state != "enqueued":
            continue
        for pdf_id in due:
            await redis.incr(keys[pdf_id])
            await redis.expire(keys[pdf_id], 3 * 24 * 60 * 60)
        started[uid] = due
    if started:
        logger.info("re-started lost intake scrapes: %s", json.dumps(started))
    return started
