"""Durable university-by-university refresh / ingest runs
(docs/adr-intake-based-courses.md, "Batch runs").

A run = one university. Its items = PAGE URLs. The checkpoint is the item
table, not Celery memory, so a crash, a restart or a quota pause resumes at
the first still-pending item.

Per item (one page): fetch -> [unchanged? skip] -> AI extract -> code guards
-> apply to the catalog (scoped) -> render+save the intake PDFs WITHOUT
enqueueing. After the loop ONE selective scrape of every pushed pdf is enqueued
(a scrape per intake would fight the per-university scrape lock).

An AUTO run (the one-click update, scope {"auto": true}) first finds its own
pages (services/auto_update.py), reads general pages after course pages, tries
failed pages once more, and joins the general facts into the intakes at the end.

A run left behind by a crash or restart is picked up by resume_interrupted().

Failure policy:
  quota / credits exhausted (LLMRateLimitError)  -> run PAUSED, item back to
        pending, nothing lost; resumes automatically (beat) or by hand
  thin / blocked page                            -> item needs_paste (data stays blank)
  gone / fetch error / unreadable AI output      -> item skipped with error_class,
        retried by hand ("retry skipped"), never blocks the rest
Nothing here cuts over; students see nothing new until the manual cutover.
"""

import asyncio
import logging
import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import (
    auto_update,
    courses,
    general_info,
    intake_push,
    requirements_rollup,
    scrape_lock,
)
from app.services.course_extraction import (
    Issue,
    VerifiedPage,
    extract_courses_from_page,
    verify_extraction,
)
from app.services.course_ingest import IngestReport, apply_page
from app.services.llm import (
    LLMDailyQuotaError,
    LLMModelUnavailableError,
    LLMOutputError,
    LLMRateLimitError,
    StructuredLLM,
    seconds_until_quota_reset,
)
from app.services.page_fetch import MIN_KEYWORD_HITS, PageFetcher, content_hash, keyword_hits
from app.services.sitemap_discovery import normalize_candidate

logger = logging.getLogger(__name__)

RunStatus = Literal[
    "queued", "running", "paused", "completed", "completed_with_errors", "cancelled"
]
RunMode = Literal["refresh", "ingest"]
ACTIVE_STATUSES = ("queued", "running", "paused")
MAX_ITEMS_PER_RUN = 2000
REFRESH_LOCK_KIND = "refresh"


class RunNotFoundError(Exception):
    def __init__(self, run_id: int) -> None:
        super().__init__(f"refresh run {run_id!r} not found")
        self.run_id = run_id


class RunAlreadyActiveError(Exception):
    def __init__(self, run_id: int) -> None:
        super().__init__(f"refresh run {run_id!r} is already active for this university")
        self.run_id = run_id


class NothingToRefreshError(Exception):
    pass


class RunStateError(Exception):
    pass


class RunItem(BaseModel):
    id: int
    run_id: int
    url: str
    position: int
    state: str
    error_class: str | None
    error_detail: str | None
    attempts: int
    result: dict[str, Any]


class Run(BaseModel):
    id: int
    master_university_id: str
    status: str
    pause_reason: str | None
    mode: str
    scope: dict[str, Any]
    result: dict[str, Any]
    created_by: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None
    counts: dict[str, int] = Field(default_factory=dict)


# ── SQL ───────────────────────────────────────────────────────────────

_RUN_COLS = (
    "id, master_university_id, status, pause_reason, mode, scope, result, created_by, "
    "created_at, started_at, finished_at"
)
_ITEM_COLS = "id, run_id, url, position, state, error_class, error_detail, attempts, result"

_INSERT_RUN = text(f"""
    INSERT INTO refresh_run (master_university_id, mode, scope, created_by)
    VALUES (:uid, :mode, CAST(:scope AS JSONB), :created_by) RETURNING {_RUN_COLS}
""")
_INSERT_ITEM = text("""
    INSERT INTO refresh_run_item (run_id, url, normalized_url, position)
    VALUES (:run_id, :url, :norm, :position) ON CONFLICT DO NOTHING
""")
_SELECT_RUN = text(f"SELECT {_RUN_COLS} FROM refresh_run WHERE id = :id")
_SELECT_ACTIVE = text(
    "SELECT id FROM refresh_run WHERE master_university_id = :uid "
    "AND status IN ('queued', 'running', 'paused') LIMIT 1"
)
_COUNTS = text("SELECT state, count(*) FROM refresh_run_item WHERE run_id = :id GROUP BY state")
_NEXT_PENDING = text(f"""
    SELECT {_ITEM_COLS} FROM refresh_run_item
    WHERE run_id = :id AND state = 'pending' ORDER BY position LIMIT 1
""")
_SET_RUN = text("""
    UPDATE refresh_run SET
        status = CAST(:status AS VARCHAR),
        pause_reason = :pause_reason,
        task_id = COALESCE(CAST(:task_id AS VARCHAR), task_id),
        started_at = CASE WHEN CAST(:status AS VARCHAR) = 'running' AND started_at IS NULL
                          THEN CURRENT_TIMESTAMP ELSE started_at END,
        finished_at = CASE WHEN CAST(:status AS VARCHAR)
                                IN ('completed', 'completed_with_errors', 'cancelled')
                           THEN CURRENT_TIMESTAMP ELSE NULL END,
        updated_at = CURRENT_TIMESTAMP
    WHERE id = :id
""")
_SET_RUN_RESULT = text(
    "UPDATE refresh_run SET result = CAST(:result AS JSONB), updated_at = CURRENT_TIMESTAMP "
    "WHERE id = :id"
)
_SET_ITEM = text("""
    UPDATE refresh_run_item SET
        state = CAST(:state AS VARCHAR), error_class = :error_class, error_detail = :error_detail,
        result = CAST(:result AS JSONB),
        attempts = attempts + CASE WHEN CAST(:state AS VARCHAR) IN ('pending') THEN 0 ELSE 1 END,
        started_at = CASE WHEN CAST(:state AS VARCHAR) = 'running'
                          THEN CURRENT_TIMESTAMP ELSE started_at END,
        finished_at = CASE WHEN CAST(:state AS VARCHAR) IN ('done', 'skipped', 'needs_paste')
                           THEN CURRENT_TIMESTAMP ELSE NULL END
    WHERE id = :id
""")
_SELECT_ITEM = text(
    f"SELECT {_ITEM_COLS} FROM refresh_run_item WHERE id = :id AND run_id = :run_id"
)
_REQUEUE_SKIPPED = text("""
    UPDATE refresh_run_item SET state = 'pending', error_class = NULL, error_detail = NULL,
        finished_at = NULL
    WHERE run_id = :id AND state = 'skipped'
""")
_REQUEUE_RUNNING = text(
    "UPDATE refresh_run_item SET state = 'pending' WHERE run_id = :id AND state = 'running'"
)
# attempts counts "running" and the result, so < 3 means tried once: one more try
_RETRY_TRANSIENT = text("""
    UPDATE refresh_run_item SET state = 'pending', error_class = NULL, error_detail = NULL,
        finished_at = NULL
    WHERE run_id = :id AND state = 'skipped' AND attempts < 3
      AND error_class IN ('fetch_error', 'unexpected', 'extraction_failed')
    RETURNING id
""")
# The server runs ONE worker that does one job at a time. A big update would hold it
# for hours and a short job (finding a site's course pages) would wait behind it, so
# an update works in slices and goes to the back of the line between them.
REFRESH_SLICE_SECONDS = 5 * 60.0
SLICE_PAUSE_REASON = "time_slice"

_RESUMABLE = text("""
    SELECT id, master_university_id, status, pause_reason FROM refresh_run
    WHERE status IN ('paused', 'running')
       OR (status = 'queued' AND updated_at < CURRENT_TIMESTAMP - INTERVAL '30 minutes')
    ORDER BY id
""")
_UNIVERSITY_NAME = text(
    "SELECT university_name FROM university_metadata WHERE master_university_id = :uid"
)
_SOURCES_FOR_SCOPE = text("""
    SELECT DISTINCT ON (cs.normalized_url) cs.url, cs.normalized_url
    FROM course_source cs JOIN course c ON c.id = cs.course_id
    WHERE c.master_university_id = :uid AND cs.state != 'gone'
      AND cs.url LIKE 'http%'  -- hand-pasted text (manual://) has no page to re-read
      AND (CAST(:no_scope AS BOOLEAN) OR EXISTS (
            SELECT 1 FROM course_intake ci
            WHERE ci.course_id = c.id AND ci.id = ANY(:intake_ids) AND ci.status = 'active'))
    ORDER BY cs.normalized_url
""")
_ACCEPTED_URLS = text("""
    SELECT url, normalized_url FROM discovered_url
    WHERE master_university_id = :uid AND state = 'accepted'
      AND category = 'course_detail'
    ORDER BY normalized_url
""")
_MARK_SOURCE_GONE = text("""
    UPDATE course_source SET state = 'gone', last_seen_at = CURRENT_TIMESTAMP
    WHERE normalized_url = :norm
      AND course_id IN (SELECT id FROM course WHERE master_university_id = :uid)
""")
_IGNORE_DISCOVERED = text("""
    UPDATE discovered_url SET state = 'ignored'
    WHERE master_university_id = :uid AND normalized_url = :norm AND state = 'accepted'
""")
_SOURCE_HASHES = text("""
    SELECT cs.content_hash, cs.state FROM course_source cs
    JOIN course c ON c.id = cs.course_id
    WHERE c.master_university_id = :uid AND cs.normalized_url = :norm
""")
_MARK_INGESTED = text(
    "UPDATE discovered_url SET last_ingested_at = CURRENT_TIMESTAMP, content_hash = :hash "
    "WHERE master_university_id = :uid AND normalized_url = :norm"
)
_RESOLVE_MONTH_YEAR = text("""
    SELECT ci.id FROM course_intake ci JOIN course c ON c.id = ci.course_id
    WHERE c.master_university_id = :uid
      AND ci.intake_month IS NOT DISTINCT FROM CAST(:month AS SMALLINT)
      AND ci.intake_term IS NOT DISTINCT FROM CAST(:term AS VARCHAR)
      AND ci.intake_year = :year AND ci.status = 'active'
""")


def _js(value: Any) -> str:
    import json

    return json.dumps(value, default=str)


def _row_to_run(row: Any, counts: dict[str, int]) -> Run:
    return Run(
        id=row[0],
        master_university_id=row[1],
        status=row[2],
        pause_reason=row[3],
        mode=row[4],
        scope=row[5] or {},
        result=row[6] or {},
        created_by=row[7],
        created_at=row[8].isoformat(),
        started_at=row[9].isoformat() if row[9] else None,
        finished_at=row[10].isoformat() if row[10] else None,
        counts=counts,
    )


def _row_to_item(row: Any) -> RunItem:
    return RunItem(
        id=row[0],
        run_id=row[1],
        url=row[2],
        position=row[3],
        state=row[4],
        error_class=row[5],
        error_detail=row[6],
        attempts=row[7],
        result=row[8] or {},
    )


# ── reads ─────────────────────────────────────────────────────────────


async def get_run(engine: AsyncEngine, run_id: int) -> Run:
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_RUN, {"id": run_id})).first()
        if row is None:
            raise RunNotFoundError(run_id)
        counts = {s: int(n) for s, n in (await conn.execute(_COUNTS, {"id": run_id})).all()}
    return _row_to_run(row, counts)


async def get_university_run(engine: AsyncEngine, university_id: str, run_id: int) -> Run:
    run = await get_run(engine, run_id)
    if run.master_university_id != university_id:
        raise RunNotFoundError(run_id)
    return run


async def latest_run(engine: AsyncEngine, university_id: str) -> Run | None:
    async with engine.connect() as conn:
        run_id = (
            await conn.execute(
                text(
                    "SELECT id FROM refresh_run WHERE master_university_id = :uid "
                    "ORDER BY created_at DESC, id DESC LIMIT 1"
                ),
                {"uid": university_id},
            )
        ).scalar()
    return await get_run(engine, int(run_id)) if run_id else None


async def list_items(
    engine: AsyncEngine,
    run_id: int,
    *,
    state: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[RunItem]:
    where = "run_id = :id" + (" AND state = :state" if state else "")
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_ITEM_COLS} FROM refresh_run_item WHERE {where} "
                    "ORDER BY position LIMIT :limit OFFSET :offset"
                ),
                {"id": run_id, "state": state, "limit": limit, "offset": offset},
            )
        ).all()
    return [_row_to_item(r) for r in rows]


# ── create / control ──────────────────────────────────────────────────


async def create_run(
    engine: AsyncEngine,
    university_id: str,
    *,
    mode: RunMode,
    intake_ids: list[int] | None = None,
    month: int | None = None,
    year: int | None = None,
    term: str | None = None,
    page_url: str | None = None,
    auto: bool = False,
    created_by: str | None = None,
) -> Run:
    """refresh: pages of the existing courses' sources (optionally only those
    describing the given intakes / one month+year). ingest: every accepted
    course_detail page from discovery. auto: the one-click update; its pages are
    found by the worker. One active run per university."""
    if auto:
        return await _create_auto_run(engine, university_id, month, year, created_by, term)
    async with engine.connect() as conn:
        active = (await conn.execute(_SELECT_ACTIVE, {"uid": university_id})).scalar()
        if active:
            raise RunAlreadyActiveError(int(active))
        scoped: list[int] = list(intake_ids or [])
        has_period = (month is not None or term is not None) and year is not None
        if has_period:
            scoped += [
                int(r[0])
                for r in (
                    await conn.execute(
                        _RESOLVE_MONTH_YEAR,
                        {"uid": university_id, "month": month, "term": term, "year": year},
                    )
                ).all()
            ]
        scoped = sorted(set(scoped))
        if mode == "ingest" and page_url:
            # one link typed in by the admin: only this page goes through the flow
            rows = [(page_url, normalize_candidate(page_url))]
            scope: dict[str, Any] = {"page_url": page_url}
        elif mode == "ingest":
            rows = (await conn.execute(_ACCEPTED_URLS, {"uid": university_id})).all()
            scope = {}
        else:
            filtered = bool(intake_ids) or has_period
            rows = (
                await conn.execute(
                    _SOURCES_FOR_SCOPE,
                    {"uid": university_id, "no_scope": not filtered, "intake_ids": scoped},
                )
            ).all()
            scope = {"intake_ids": scoped} if filtered else {}
            if has_period:
                scope.update({"month": month, "term": term, "year": year})
    if not rows:
        raise NothingToRefreshError(
            "no pages to process: run discovery and accept course pages first"
            if mode == "ingest"
            else "no web page to re-read for these courses (courses added by hand have none)"
        )
    rows = rows[:MAX_ITEMS_PER_RUN]
    async with engine.begin() as conn:
        run_row = (
            await conn.execute(
                _INSERT_RUN,
                {"uid": university_id, "mode": mode, "scope": _js(scope), "created_by": created_by},
            )
        ).one()
        await conn.execute(
            _INSERT_ITEM,
            [
                {"run_id": run_row[0], "url": r[0], "norm": r[1], "position": i}
                for i, r in enumerate(rows)
            ],
        )
    return await get_run(engine, run_row[0])


async def _create_auto_run(
    engine: AsyncEngine,
    university_id: str,
    month: int | None,
    year: int | None,
    created_by: str | None,
    term: str | None = None,
) -> Run:
    async with engine.connect() as conn:
        active = (await conn.execute(_SELECT_ACTIVE, {"uid": university_id})).scalar()
    if active:
        raise RunAlreadyActiveError(int(active))
    if not await auto_update.can_update(engine, university_id):
        raise NothingToRefreshError("save the official website of this university first")
    scope: dict[str, Any] = {"auto": True}
    if (month is not None or term is not None) and year is not None:
        scope.update({"month": month, "term": term, "year": year})
    async with engine.begin() as conn:
        run_row = (
            await conn.execute(
                _INSERT_RUN,
                {
                    "uid": university_id,
                    "mode": "ingest",
                    "scope": _js(scope),
                    "created_by": created_by,
                },
            )
        ).one()
    return await get_run(engine, run_row[0])


async def _set_run(
    engine: AsyncEngine,
    run_id: int,
    status: RunStatus,
    *,
    pause_reason: str | None = None,
    task_id: str | None = None,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _SET_RUN,
            {"id": run_id, "status": status, "pause_reason": pause_reason, "task_id": task_id},
        )


async def _set_item(
    engine: AsyncEngine,
    item_id: int,
    state: str,
    *,
    error_class: str | None = None,
    error_detail: str | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _SET_ITEM,
            {
                "id": item_id,
                "state": state,
                "error_class": error_class,
                "error_detail": (error_detail or "")[:500] or None,
                "result": _js(result or {}),
            },
        )


async def cancel_run(engine: AsyncEngine, university_id: str, run_id: int) -> Run:
    run = await get_university_run(engine, university_id, run_id)
    if run.status not in ACTIVE_STATUSES:
        raise RunStateError(f"run is {run.status}, not active")
    await _set_run(engine, run_id, "cancelled")
    return await get_run(engine, run_id)


async def prepare_resume(
    engine: AsyncEngine, university_id: str, run_id: int, *, retry_skipped: bool = False
) -> Run:
    """Makes a paused run (or a finished-with-errors one, with retry_skipped)
    runnable again; the caller enqueues the Celery task."""
    run = await get_university_run(engine, university_id, run_id)
    if run.status == "paused":
        pass
    elif run.status == "completed_with_errors" and retry_skipped:
        pass
    else:
        raise RunStateError(f"run is {run.status}; nothing to resume")
    async with engine.begin() as conn:
        await conn.execute(_REQUEUE_RUNNING, {"id": run_id})
        if retry_skipped:
            await conn.execute(_REQUEUE_SKIPPED, {"id": run_id})
    await _set_run(engine, run_id, "queued")
    return await get_run(engine, run_id)


# ── processing ────────────────────────────────────────────────────────


class ItemOutcome(BaseModel):
    state: Literal["done", "skipped", "needs_paste"]
    error_class: str | None = None
    error_detail: str | None = None
    result: dict[str, Any] = Field(default_factory=dict)
    pushed_pdf_ids: list[str] = Field(default_factory=list)


def _issues_summary(issues: list[Issue]) -> list[dict[str, Any]]:
    return [i.model_dump() for i in issues[:20]]


async def _unchanged(engine: AsyncEngine, university_id: str, norm: str, hash_: str) -> bool:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SOURCE_HASHES, {"uid": university_id, "norm": norm})).all()
    return bool(rows) and all(r[0] == hash_ and r[1] == "ok" for r in rows)


async def _has_source(engine: AsyncEngine, university_id: str, norm: str) -> bool:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SOURCE_HASHES, {"uid": university_id, "norm": norm})).all()
    return bool(rows)


async def _extract_apply_push(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    llm: StructuredLLM,
    university_id: str,
    university_name: str,
    url: str,
    page_text: str,
    page_hash: str | None,
    *,
    source_state: str,
    only_intake_ids: set[int] | None,
    actor: str | None,
) -> ItemOutcome:
    try:
        extraction = await extract_courses_from_page(
            llm, university_name=university_name, page_url=url, page_text=page_text
        )
    except LLMOutputError as exc:
        return ItemOutcome(state="skipped", error_class="extraction_failed", error_detail=str(exc))
    verified: VerifiedPage = verify_extraction(page_text, extraction)
    if not verified.courses:
        return ItemOutcome(
            state="done",
            result={
                "no_courses": True,
                "is_course_page": verified.is_course_page,
                "issues": _issues_summary(verified.issues),
            },
        )
    report: IngestReport = await apply_page(
        engine,
        university_id,
        url,
        verified,
        content_hash=page_hash,
        source_state=source_state,
        actor=actor,
        only_intake_ids=only_intake_ids,
    )
    pushed: list[str] = []
    page_intakes: list[dict[str, Any]] = []
    for intake_id in report.intake_ids:
        intake = await courses.get_intake(engine, intake_id)
        page_intakes.append(intake.data.model_dump(mode="json"))
        if intake.status != "active" or not intake.needs_push:
            continue
        course_id = intake.course_id
        result = await intake_push.push_intake(
            engine, settings, redis, university_id, course_id, intake_id, enqueue=False
        )
        pushed.append(result.pdf_id)
    # facts on THIS page are proposed for the university's requirement fields
    # (lowest number / any-True) and wait for review. Best effort: a failure here
    # must not undo the page; the next run reads the page again.
    facts_staged: list[str] = []
    facts_error: str | None = None
    try:
        rolled = await requirements_rollup.stage_for_intakes(
            engine, llm, university_id, page_intakes
        )
        facts_staged = list(rolled.fields_staged)
    except Exception as exc:  # noqa: BLE001
        logger.exception("requirements rollup failed for %s", url)
        facts_error = f"{type(exc).__name__}: {exc}"[:300]
    return ItemOutcome(
        state="done",
        result={
            **report.model_dump(exclude={"intake_ids"}),
            "issues": _issues_summary(verified.issues),
            "facts_staged": facts_staged,
            "facts_error": facts_error,
        },
        pushed_pdf_ids=pushed,
    )


async def _read_general(
    engine: AsyncEngine,
    llm: StructuredLLM,
    university_id: str,
    university_name: str,
    url: str,
    norm: str,
    page_text: str,
    page_hash: str,
) -> ItemOutcome:
    try:
        result = await auto_update.read_general(
            engine, llm, university_id, university_name, url, norm, page_text, page_hash
        )
    except LLMOutputError as exc:
        return ItemOutcome(state="skipped", error_class="extraction_failed", error_detail=str(exc))
    return ItemOutcome(state="done", result=result)


async def process_item(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    fetcher: PageFetcher,
    llm: StructuredLLM,
    run: Run,
    item: RunItem,
    university_name: str,
    actor: str | None = None,
) -> ItemOutcome:
    """LLMRateLimitError propagates: the caller pauses the run."""
    uid = run.master_university_id
    norm = normalize_candidate(item.url)
    general = await auto_update.is_general_page(engine, uid, norm)
    fetched = await fetcher.fetch(item.url)
    if fetched.kind in ("ok", "thin") and fetched.text and fetched.reason != "non_html":
        # EVERY page (course, fees, admissions) must show enough important keywords. If not,
        # whatever its URL says, the page is dropped: no AI call, not in "needs paste", and its
        # URL is set to "ignored" so the next run does not fetch it again. (An EMPTY page has
        # no text to judge and still goes to the paste list.)
        if keyword_hits(fetched.text) < MIN_KEYWORD_HITS and not await _has_source(
            engine, uid, norm
        ):
            async with engine.begin() as conn:
                await conn.execute(_IGNORE_DISCOVERED, {"uid": uid, "norm": norm})
            return ItemOutcome(
                state="skipped",
                error_class="not_relevant",
                error_detail="too few important course/fee/admission keywords on the page",
            )
    if fetched.kind in ("thin", "blocked"):
        if run.mode == "ingest" and await _has_source(engine, uid, norm):
            # already turned into a course earlier (e.g. from pasted text) and the live page
            # is too thin to compare: nothing to re-read, and no new paste is asked for
            return ItemOutcome(state="done", result={"unverifiable": True})
        return ItemOutcome(
            state="needs_paste",
            error_class=fetched.kind,
            error_detail=fetched.reason,
            result={"reason": fetched.reason},
        )
    if fetched.kind == "gone":
        async with engine.begin() as conn:
            await conn.execute(_MARK_SOURCE_GONE, {"uid": uid, "norm": norm})
        await general_info.replace_page_facts(engine, uid, norm, [])
        return ItemOutcome(state="skipped", error_class="gone", error_detail=fetched.reason)
    if fetched.kind == "error":
        return ItemOutcome(state="skipped", error_class="fetch_error", error_detail=fetched.reason)
    if general:
        page_hash = fetched.content_hash or content_hash(fetched.text)
        if await auto_update.general_page_unchanged(engine, uid, norm, page_hash):
            return ItemOutcome(state="done", result={"general": True, "unchanged": True})
        return await _read_general(
            engine, llm, uid, university_name, item.url, norm, fetched.text, page_hash
        )
    if fetched.content_hash and await _unchanged(engine, uid, norm, fetched.content_hash):
        # same raw content as last time: no AI call, nothing to update
        return ItemOutcome(state="done", result={"unchanged": True})
    only = set(run.scope.get("intake_ids", [])) if run.scope.get("intake_ids") else None
    outcome = await _extract_apply_push(
        engine,
        settings,
        redis,
        llm,
        uid,
        university_name,
        item.url,
        fetched.text,
        fetched.content_hash,
        source_state="ok",
        only_intake_ids=only if run.mode == "refresh" else None,
        actor=actor,
    )
    if run.mode == "ingest" and outcome.state == "done":
        async with engine.begin() as conn:
            await conn.execute(
                _MARK_INGESTED, {"uid": uid, "norm": norm, "hash": fetched.content_hash}
            )
    return outcome


async def _merge_pushed(engine: AsyncEngine, run_id: int, new_ids: list[str]) -> None:
    if not new_ids:
        return
    async with engine.begin() as conn:
        current = (
            await conn.execute(
                text("SELECT result FROM refresh_run WHERE id = :id"), {"id": run_id}
            )
        ).scalar() or {}
        merged = sorted({*current.get("pdf_ids", []), *new_ids})
        current["pdf_ids"] = merged
        await conn.execute(_SET_RUN_RESULT, {"id": run_id, "result": _js(current)})


async def _finish(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    llm: StructuredLLM,
    university_id: str,
    run_id: int,
) -> Run:
    """Join the general facts into the intakes, enqueue the ONE staging scrape for
    everything pushed, then settle the status."""
    run = await get_run(engine, run_id)
    joined = await auto_update.join_and_push(
        engine,
        settings,
        redis,
        llm,
        university_id,
        push_all_pending=bool(run.scope.get("auto")),
    )
    await _merge_pushed(engine, run_id, joined.pdf_ids)
    run = await get_run(engine, run_id)
    pdf_ids: list[str] = list(run.result.get("pdf_ids", []))
    result = dict(run.result)
    result["intakes_joined"] = joined.intakes_joined
    if joined.push_errors:
        result["push_errors"] = joined.push_errors[:20]
    if pdf_ids and not result.get("scrape_task_id"):
        state, task_id = await intake_push.enqueue_scrape_many(redis, university_id, pdf_ids)
        result["scrape"] = state
        result["scrape_task_id"] = task_id
    async with engine.begin() as conn:
        await conn.execute(_SET_RUN_RESULT, {"id": run_id, "result": _js(result)})
    counts = run.counts
    troubled = counts.get("skipped", 0) + counts.get("needs_paste", 0)
    await _set_run(engine, run_id, "completed_with_errors" if troubled else "completed")
    return await get_run(engine, run_id)


async def _prepare_items(
    engine: AsyncEngine, fetcher: PageFetcher, llm: StructuredLLM, run: Run
) -> None:
    """Items and the "prepared" mark are written together, so a restart either
    prepares again from the start or goes straight to the first pending page."""
    pages, notes = await auto_update.prepare(engine, fetcher, llm, run.master_university_id)
    async with engine.begin() as conn:
        for position, (url, norm) in enumerate(pages[:MAX_ITEMS_PER_RUN]):
            await conn.execute(
                _INSERT_ITEM, {"run_id": run.id, "url": url, "norm": norm, "position": position}
            )
        await conn.execute(_SET_RUN_RESULT, {"id": run.id, "result": _js({**run.result, **notes})})


async def run_refresh(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    fetcher: PageFetcher,
    llm: StructuredLLM,
    run_id: int,
    task_id: str | None = None,
    slice_seconds: float | None = None,
) -> Run:
    """Processes pending items until none are left, the run is cancelled, or
    the AI quota runs out (-> paused). Safe to call again after any stop.
    With slice_seconds, it stops after that long with status queued and
    pause_reason SLICE_PAUSE_REASON; the caller enqueues it again."""
    task_id = task_id or uuid.uuid4().hex
    slice_started = time.monotonic()
    run = await get_run(engine, run_id)
    uid = run.master_university_id
    if run.status in ("cancelled", "completed", "completed_with_errors"):
        return run
    if not await scrape_lock.acquire(redis, uid, task_id, kind=REFRESH_LOCK_KIND):
        return run  # another worker is already driving this university
    heartbeat = asyncio.create_task(
        scrape_lock.renew_locks_periodically(redis, uid, task_id, (REFRESH_LOCK_KIND,))
    )
    try:
        async with engine.connect() as conn:
            name = (await conn.execute(_UNIVERSITY_NAME, {"uid": uid})).scalar() or uid
        await _set_run(engine, run_id, "running", task_id=task_id)
        # we hold the lock, so an item still "running" was left by a worker that died
        async with engine.begin() as conn:
            await conn.execute(_REQUEUE_RUNNING, {"id": run_id})
        auto = bool(run.scope.get("auto"))
        if auto and not run.result.get("prepared"):
            try:
                await _prepare_items(engine, fetcher, llm, run)
            except LLMRateLimitError as exc:
                await _set_run(engine, run_id, "paused", pause_reason=_quota_pause_reason(exc))
                return await get_run(engine, run_id)
        while True:
            await scrape_lock.renew(redis, uid, task_id, kind=REFRESH_LOCK_KIND)
            current = await get_run(engine, run_id)
            if current.status == "cancelled":
                return current
            async with engine.connect() as conn:
                row = (await conn.execute(_NEXT_PENDING, {"id": run_id})).first()
            if row is None:
                if auto:
                    async with engine.begin() as conn:
                        again = (await conn.execute(_RETRY_TRANSIENT, {"id": run_id})).all()
                    if again:
                        continue
                break
            if slice_seconds is not None and time.monotonic() - slice_started >= slice_seconds:
                await _set_run(engine, run_id, "queued", pause_reason=SLICE_PAUSE_REASON)
                return await get_run(engine, run_id)
            item = _row_to_item(row)
            await _set_item(engine, item.id, "running")
            try:
                outcome = await process_item(
                    engine, settings, redis, fetcher, llm, current, item, str(name)
                )
            except LLMRateLimitError as exc:
                await _set_item(engine, item.id, "pending")
                await _set_run(engine, run_id, "paused", pause_reason=_quota_pause_reason(exc))
                return await get_run(engine, run_id)
            except LLMModelUnavailableError as exc:
                # every page would fail the same way: stop, do not mark pages skipped
                await _set_item(engine, item.id, "pending")
                await _set_run(
                    engine, run_id, "paused", pause_reason=f"AI model unavailable: {exc}"[:300]
                )
                return await get_run(engine, run_id)
            except Exception as exc:  # one broken page must never stop the batch
                logger.exception("refresh item %s failed", item.id)
                outcome = ItemOutcome(
                    state="skipped", error_class="unexpected", error_detail=repr(exc)
                )
            await _set_item(
                engine,
                item.id,
                outcome.state,
                error_class=outcome.error_class,
                error_detail=outcome.error_detail,
                result=outcome.result,
            )
            await _merge_pushed(engine, run_id, outcome.pushed_pdf_ids)
        return await _finish(engine, settings, redis, llm, uid, run_id)
    finally:
        heartbeat.cancel()
        await scrape_lock.release(redis, uid, task_id, kind=REFRESH_LOCK_KIND)


# ── paste (thin / blocked pages) ──────────────────────────────────────


class TextImportResult(BaseModel):
    courses_created: int
    intakes_created: int
    intakes_updated: int
    pdfs_pushed: int
    scrape: str
    issues: list[str] = Field(default_factory=list)
    message: str | None = None
    facts_staged: list[str] = Field(default_factory=list)
    facts_error: str | None = None


async def add_from_text(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    llm: StructuredLLM,
    university_id: str,
    text_: str,
    *,
    source_url: str | None = None,
    course_info: dict[str, str] | None = None,
    actor: str | None = None,
) -> TextImportResult:
    """ "Add course manually": the admin pastes everything about a course (all its
    intakes together). It goes through the SAME extraction, guards and apply path
    as a website page, so the AI separates the intakes and an existing course is
    updated, never duplicated. LLMRateLimitError propagates."""
    async with engine.connect() as conn:
        name = (await conn.execute(_UNIVERSITY_NAME, {"uid": university_id})).scalar()
    # the admin's own course fields lead the text, so the guards see the real name/degree/mode
    header = "".join(
        f"{label}: {value.strip()}\n"
        for label, key in (
            ("Course", "course_name"),
            ("Degree level", "degree_level"),
            ("Campus", "campus"),
            ("Study mode", "study_mode"),
            ("Duration", "duration"),
        )
        if (value := (course_info or {}).get(key)) and value.strip()
    )
    if header:
        text_ = f"{header}\n{text_}"
    digest = content_hash(text_)
    url = (source_url or "").strip() or f"manual://text/{digest[:16]}"
    outcome = await _extract_apply_push(
        engine,
        settings,
        redis,
        llm,
        university_id,
        str(name or university_id),
        url,
        text_,
        digest,
        source_state="pasted",
        only_intake_ids=None,
        actor=actor,
    )
    result = outcome.result
    scrape = "none"
    if outcome.pushed_pdf_ids:
        scrape, _ = await intake_push.enqueue_scrape_many(
            redis, university_id, outcome.pushed_pdf_ids
        )
    if outcome.state != "done" or result.get("no_courses"):
        return TextImportResult(
            courses_created=0,
            intakes_created=0,
            intakes_updated=0,
            pdfs_pushed=0,
            scrape=scrape,
            issues=list(result.get("issues", [])),
            message=outcome.error_detail
            or "No course could be read from this text. Include the course name and its details.",
        )
    return TextImportResult(
        courses_created=int(result.get("courses_created", 0)),
        intakes_created=int(result.get("intakes_created", 0)),
        intakes_updated=int(result.get("intakes_updated", 0)),
        pdfs_pushed=len(outcome.pushed_pdf_ids),
        scrape=scrape,
        issues=list(result.get("issues", [])),
        facts_staged=list(result.get("facts_staged", [])),
        facts_error=result.get("facts_error"),
    )


async def paste_item(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    llm: StructuredLLM,
    university_id: str,
    run_id: int,
    item_id: int,
    pasted_text: str,
    actor: str | None = None,
) -> RunItem:
    """The admin pasted the page text for a needs_paste (or skipped) item: the
    same extract -> guards -> apply -> push path, source state 'pasted'. The
    pasted text is used once and never stored, so a later run cannot silently
    reuse stale text. LLMRateLimitError propagates (item stays as it was)."""
    run = await get_university_run(engine, university_id, run_id)
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_ITEM, {"id": item_id, "run_id": run_id})).first()
        name = (
            await conn.execute(_UNIVERSITY_NAME, {"uid": university_id})
        ).scalar() or university_id
    if row is None:
        raise RunNotFoundError(run_id)
    item = _row_to_item(row)
    if item.state not in ("needs_paste", "skipped"):
        raise RunStateError(f"item is {item.state}; only needs_paste or skipped can take a paste")
    only = set(run.scope.get("intake_ids", [])) if run.scope.get("intake_ids") else None
    norm = normalize_candidate(item.url)
    if await auto_update.is_general_page(engine, university_id, norm):
        outcome = await _read_general(
            engine,
            llm,
            university_id,
            str(name),
            item.url,
            norm,
            pasted_text,
            content_hash(pasted_text),
        )
        if outcome.state == "done":
            joined = await auto_update.join_and_push(
                engine, settings, redis, llm, university_id, push_all_pending=False
            )
            outcome.pushed_pdf_ids = joined.pdf_ids
        return await _finish_paste(engine, redis, university_id, run, item, outcome, pasted_text)
    outcome = await _extract_apply_push(
        engine,
        settings,
        redis,
        llm,
        university_id,
        str(name),
        item.url,
        pasted_text,
        content_hash(pasted_text),
        source_state="pasted",
        only_intake_ids=only if run.mode == "refresh" else None,
        actor=actor,
    )
    return await _finish_paste(engine, redis, university_id, run, item, outcome, pasted_text)


async def _finish_paste(
    engine: AsyncEngine,
    redis: Redis,
    university_id: str,
    run: Run,
    item: RunItem,
    outcome: ItemOutcome,
    pasted_text: str,
) -> RunItem:
    run_id, item_id = run.id, item.id
    await _set_item(
        engine,
        item.id,
        outcome.state,
        error_class=outcome.error_class,
        error_detail=outcome.error_detail,
        result=outcome.result,
    )
    if run.mode == "ingest" and outcome.state == "done":
        # a pasted page counts as ingested: a later "create courses" run must not ask for it again
        async with engine.begin() as conn:
            await conn.execute(
                _MARK_INGESTED,
                {
                    "uid": university_id,
                    "norm": normalize_candidate(item.url),
                    "hash": content_hash(pasted_text),
                },
            )
    if outcome.pushed_pdf_ids:
        state, task_id = await intake_push.enqueue_scrape_many(
            redis, university_id, outcome.pushed_pdf_ids
        )
        await _merge_pushed(engine, run_id, outcome.pushed_pdf_ids)
        logger.info("paste push: scrape %s task %s", state, task_id)
    await _settle_if_finished(engine, run_id)
    async with engine.connect() as conn:
        updated = (await conn.execute(_SELECT_ITEM, {"id": item_id, "run_id": run_id})).one()
    return _row_to_item(updated)


async def _settle_if_finished(engine: AsyncEngine, run_id: int) -> None:
    run = await get_run(engine, run_id)
    if run.status not in ("completed", "completed_with_errors"):
        return
    troubled = run.counts.get("skipped", 0) + run.counts.get("needs_paste", 0)
    await _set_run(engine, run_id, "completed_with_errors" if troubled else "completed")


QUOTA_EXCEEDED_PREFIX = "PAUSED_QUOTA_EXCEEDED"
_RESET_AT = re.compile(r"until (\S+Z)")


def _quota_pause_reason(exc: LLMRateLimitError) -> str:
    """A daily-quota stop is a different thing from a busy minute: every key is used up
    and nothing is retried until the quota resets."""
    if isinstance(exc, LLMDailyQuotaError):
        reset = datetime.now(UTC) + timedelta(seconds=seconds_until_quota_reset())
        return (
            f"{QUOTA_EXCEEDED_PREFIX}: every API key used its daily limit; "
            f"resumes automatically after the reset, until {reset:%Y-%m-%dT%H:%M}Z"
        )
    return f"AI quota: {exc}"[:300]


def _still_waiting_for_quota_reset(status: str, pause_reason: str | None) -> bool:
    if status != "paused" or not pause_reason or not pause_reason.startswith(QUOTA_EXCEEDED_PREFIX):
        return False
    match = _RESET_AT.search(pause_reason)
    if match is None:
        return False
    reset = datetime.strptime(match.group(1), "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)
    return datetime.now(UTC) < reset


async def resume_interrupted(engine: AsyncEngine, redis: Redis) -> list[int]:
    """Runs that stopped part-way: paused on AI quota, or left "running"/"queued"
    by a crash or restart. Marks them queued and returns their ids; the caller
    enqueues them. A run whose lock is held is alive and left alone."""
    async with engine.connect() as conn:
        rows = (await conn.execute(_RESUMABLE)).all()
    resumed: list[int] = []
    for run_id, university_id, status, pause_reason in rows:
        if _still_waiting_for_quota_reset(status, pause_reason):
            continue
        if status != "paused" and await scrape_lock.holder(
            redis, university_id, kind=REFRESH_LOCK_KIND
        ):
            continue
        async with engine.begin() as conn:
            await conn.execute(_REQUEUE_RUNNING, {"id": run_id})
        await _set_run(engine, run_id, "queued")
        resumed.append(int(run_id))
    return resumed
