"""Celery worker: `celery -A app.worker.celery_app worker` (or `make worker`).

Tasks are sync Celery entrypoints that run the async service pipeline via
asyncio.run with a per-task engine — the FastAPI lifespan clients are not
available in the worker process.
"""

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any

from celery import Celery
from celery.result import AsyncResult
from celery.signals import worker_ready
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import (
    admin_actions,
    alumni_intake,
    cutover,
    old_data,
    report_delivery,
    scrape_lock,
    scrape_progress,
    scraping,
    upload_status,
)

logger = logging.getLogger(__name__)

celery_app = Celery(
    "ai_recom",
    broker=get_settings().redis_url,
    backend=get_settings().redis_url,
)
celery_app.conf.task_track_started = True

_TERMINAL_STATES = {"SUCCESS", "FAILURE", "REVOKED"}
_INSPECT_TIMEOUT_SECONDS = 2.0

# Lock-renewal heartbeat (scrape_lock.renew_locks_periodically) lives in
# app.services.scrape_lock, not here -- a plain service-module function so
# any future caller can reuse it without importing this worker module.


def task_is_alive(task_id: str) -> bool:
    """Whether a task could still be running (used to spot stale locks).

    Dead means provably so: the task finished (terminal state), or it STARTED
    but a worker that REPLIED to inspect doesn't have it active/reserved —
    the worker died mid-task (task_track_started is on, so STARTED is
    recorded durably).

    Silence is never death: a busy solo-pool worker cannot answer inspect
    broadcasts while it runs a task, so "no worker replied" is inconclusive
    and the task is assumed alive — a lock must never be stolen from a task
    that could still be running. Likewise a PENDING task counts as alive: it
    may still be queued waiting for a worker.
    """
    state = AsyncResult(task_id, app=celery_app).state
    if state in _TERMINAL_STATES:
        return False
    inspect = celery_app.control.inspect(timeout=_INSPECT_TIMEOUT_SECONDS)
    snapshots = [inspect.active(), inspect.reserved()]
    if all(snapshot is None for snapshot in snapshots):
        return True  # nobody replied — inconclusive, assume alive
    for snapshot in snapshots:
        for tasks in (snapshot or {}).values():
            if any(task.get("id") == task_id for task in tasks):
                return True
    return state != "STARTED"


async def _run_scrape_with_fresh_engine(
    master_university_id: str,
    task_id: str,
    url_ids: list[int] | None,
    pdf_ids: list[str] | None,
    skip_delta_check: bool = False,
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    renew_task = asyncio.create_task(
        scrape_lock.renew_locks_periodically(redis, master_university_id, task_id, ("scrape",))
    )
    scrape_type = "selective" if (url_ids is not None or pdf_ids is not None) else "full"
    await scrape_progress.start_run(engine, master_university_id, task_id, scrape_type)
    try:
        report = await scraping.run_scrape(
            engine,
            settings,
            master_university_id,
            url_ids=url_ids,
            pdf_ids=pdf_ids,
            task_id=task_id,
            skip_delta_check=skip_delta_check,
        )
        await scrape_progress.finish_run(engine, task_id, "success", result=report.model_dump())
        return report.model_dump()
    except Exception as exc:
        await scrape_progress.finish_run(engine, task_id, "failed", error=str(exc)[:2000])
        raise
    finally:
        renew_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await renew_task
        # success or failure, the scrape lock must not outlive the task
        try:
            await scrape_lock.release(redis, master_university_id, task_id)
        finally:
            await redis.aclose()
            await engine.dispose()


@celery_app.task(name="scrape_university", bind=True)
def scrape_university(
    self: Any,
    master_university_id: str,
    url_ids: list[int] | None = None,
    pdf_ids: list[str] | None = None,
    skip_delta_check: bool = False,
) -> dict[str, Any]:
    """Scrape sources, stage chunks + embeddings, stage the metadata delta.

    url_ids/pdf_ids narrow the run to specific sources (per-item
    re-scrape); both None = full scrape of every active source.
    skip_delta_check: see scraping.run_scrape (used by the intake flow).
    """
    return asyncio.run(
        _run_scrape_with_fresh_engine(
            master_university_id, self.request.id, url_ids, pdf_ids, skip_delta_check
        )
    )


async def _run_cutover_with_fresh_engine(
    master_university_id: str, task_id: str, verify_consistency: bool
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    renew_task = asyncio.create_task(
        scrape_lock.renew_locks_periodically(
            redis, master_university_id, task_id, ("cutover", "scrape")
        )
    )
    try:
        report = await cutover.run_cutover(
            engine, settings, redis, master_university_id, verify_consistency=verify_consistency
        )
        return report.model_dump()
    finally:
        renew_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await renew_task
        # success or failure, neither lock may outlive the task; the endpoint
        # took both (cutover + scrape) under this task id before enqueueing
        try:
            await scrape_lock.release(redis, master_university_id, task_id, kind="cutover")
            await scrape_lock.release(redis, master_university_id, task_id, kind="scrape")
        finally:
            await redis.aclose()
            await engine.dispose()


@celery_app.task(name="cutover_university", bind=True)
def cutover_university(
    self: Any, master_university_id: str, verify_consistency: bool = False
) -> dict[str, Any]:
    """Atomically promote staging chunks (staging→scraped, scraped→flagged) and
    the newest staged metadata delta to the live row — one transaction.

    verify_consistency is set by the enqueue endpoint when it took over a
    stale lock from a dead task: a run died mid-flip, so PG-vs-Pinecone drift
    is possible and must be healed (or reported) before flipping again.
    """
    return asyncio.run(
        _run_cutover_with_fresh_engine(master_university_id, self.request.id, verify_consistency)
    )


async def _run_purge_with_fresh_engine(master_university_id: str, task_id: str) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    renew_task = asyncio.create_task(
        scrape_lock.renew_locks_periodically(
            redis, master_university_id, task_id, ("cutover", "scrape")
        )
    )
    try:
        report = await admin_actions.purge_university(engine, settings, redis, master_university_id)
        return report.model_dump()
    finally:
        renew_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await renew_task
        # the route took both locks (cutover + scrape) under this task id
        # before enqueueing, same reasoning as cutover's own release above
        try:
            await scrape_lock.release(redis, master_university_id, task_id, kind="cutover")
            await scrape_lock.release(redis, master_university_id, task_id, kind="scrape")
        finally:
            await redis.aclose()
            await engine.dispose()


async def _run_delete_old_data_with_fresh_engine(
    master_university_id: str, include_requirements: bool, task_id: str
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    renew_task = asyncio.create_task(
        scrape_lock.renew_locks_periodically(
            redis, master_university_id, task_id, ("cutover", "scrape")
        )
    )
    try:
        report = await old_data.delete_old_data(
            engine, settings, redis, master_university_id, include_requirements
        )
        return report.model_dump()
    finally:
        renew_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await renew_task
        try:
            await scrape_lock.release(redis, master_university_id, task_id, kind="cutover")
            await scrape_lock.release(redis, master_university_id, task_id, kind="scrape")
        finally:
            await redis.aclose()
            await engine.dispose()


@celery_app.task(name="delete_old_data", bind=True)
def delete_old_data(
    self: Any, master_university_id: str, include_requirements: bool
) -> dict[str, Any]:
    return asyncio.run(
        _run_delete_old_data_with_fresh_engine(
            master_university_id, include_requirements, self.request.id
        )
    )


@celery_app.task(name="purge_university", bind=True)
def purge_university(self: Any, master_university_id: str) -> dict[str, Any]:
    """Clean Up / Purge: hard-delete retired content, Pinecone-first.

    Moved off the request/response cycle (2026-10, real incident: Purge was
    the one admin action still awaited directly inside its route handler,
    unlike Scrape/Cutover's enqueue+poll -- for a university with a large
    backlog of flagged/superseded chunks (exactly what accumulates after
    repeated PDF scrapes), Pinecone's batched delete-then-confirm could run
    long enough to look like the whole site had hung, when only this one
    request was actually blocked)."""
    return asyncio.run(_run_purge_with_fresh_engine(master_university_id, self.request.id))


async def _run_send_match_report_with_fresh_engine(submission_id: str) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        await report_delivery.send_match_report(engine, redis, settings, submission_id)
        return {"submission_id": submission_id, "sent": True}
    finally:
        await redis.aclose()
        await engine.dispose()


@celery_app.task(name="send_match_report", bind=True)
def send_match_report(self: Any, submission_id: str) -> dict[str, Any]:
    """Renders the full-depth match report as a PDF, creates a download
    token, and emails the student a link (app.services.report_delivery).
    No distributed lock needed here (unlike scrape_university/
    cutover_university above) -- this task is short and a duplicate send
    on a rare retry is a harmless extra email, not a correctness risk the
    way a double scrape/cutover would be."""
    return asyncio.run(_run_send_match_report_with_fresh_engine(submission_id))


async def _run_alumni_zip_upload_with_fresh_engine(
    attempt_id: str,
    temp_zip_path: str,
    zip_filename: str,
    password: str | None = None,
    uploaded_by: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        try:
            zip_bytes = await asyncio.to_thread(Path(temp_zip_path).read_bytes)
        finally:
            # Always clear the temp file once it's been read (or an attempt
            # was made to) -- it holds real PII for as short a window as
            # possible, same reasoning as every other "raw content is never
            # persisted" rule in the alumni pipeline (app/services/
            # alumni_intake.py's own module docstring).
            await asyncio.to_thread(Path(temp_zip_path).unlink, missing_ok=True)
        result = await alumni_intake.bulk_upload_zip(
            engine, settings, zip_filename, zip_bytes, password=password, uploaded_by=uploaded_by
        )
        await upload_status.set_done(redis, attempt_id, result.batch_id)
        return result.model_dump()
    except Exception as exc:
        await upload_status.set_failed(redis, attempt_id, str(exc))
        raise
    finally:
        await redis.aclose()
        await engine.dispose()


@celery_app.task(name="process_alumni_zip_upload", bind=True)
def process_alumni_zip_upload(
    self: Any,
    attempt_id: str,
    temp_zip_path: str,
    zip_filename: str,
    password: str | None = None,
    uploaded_by: str | None = None,
) -> dict[str, Any]:
    """Real OCR/PII-redaction/LLM processing for one uploaded alumni ZIP,
    moved off the request/response cycle (2026-10, see bulk_upload_zip's
    own route docstring). No distributed lock -- unlike scrape/cutover,
    different alumni ZIPs have no cross-call conflict to guard against, and
    this preserves the exact same accepted at-least-once risk profile the
    old synchronous endpoint already had (app/services/upload_status.py's
    own docstring: a retried/duplicated call can still create a duplicate
    batch -- a known, deliberately deferred limitation, not made any worse
    by this move).

    password (2026-10) opens any password-protected PDF/DOCX among this
    zip's files -- travels through Celery's own Redis broker as a plain
    task argument for the few seconds until this task picks it up, same
    transient-exposure window the zip's own raw PII bytes already get via
    temp_zip_path above; never logged, never persisted anywhere past this
    one call.

    uploaded_by (2026-10) is the enqueuing route's own admin_users.user_id
    -- the worker process has no HTTP request to read it from, so it
    travels through Celery the same way password does."""
    return asyncio.run(
        _run_alumni_zip_upload_with_fresh_engine(
            attempt_id, temp_zip_path, zip_filename, password, uploaded_by
        )
    )


# ── intake-based course catalog (docs/adr-intake-based-courses.md) ────────

_DISCOVERY_STATUS_TTL_SECONDS = 60 * 60


def discovery_status_key(master_university_id: str) -> str:
    return f"course_discovery:{master_university_id}"


_DISCOVERY_STALE_AFTER_SECONDS = 15 * 60


async def discovery_run_is_stale(redis: Redis, key: str) -> bool:
    """A "running" status whose task died (worker restarted or killed) would block
    a new discovery until the key expires. Discovery takes minutes, so a status
    that has said "running" for longer than that is treated as stopped. The age is
    read from the key's own remaining lifetime, so it also covers a key written
    before this check existed."""
    ttl = await redis.ttl(key)
    if ttl is None or ttl < 0:
        return False
    return _DISCOVERY_STATUS_TTL_SECONDS - ttl > _DISCOVERY_STALE_AFTER_SECONDS


async def _run_discovery_with_fresh_engine(
    master_university_id: str, base_url: str | None
) -> dict[str, Any]:
    import json

    from app.services import course_discovery
    from app.services.llm import LLMRateLimitError, get_structured_llm
    from app.services.page_fetch import HttpxPageFetcher

    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    key = discovery_status_key(master_university_id)
    await redis.set(key, json.dumps({"status": "running"}), ex=_DISCOVERY_STATUS_TTL_SECONDS)
    try:
        resolved = await course_discovery.resolve_base_url(engine, master_university_id, base_url)
        async with HttpxPageFetcher() as fetcher:
            report = await course_discovery.discover(
                engine, fetcher, get_structured_llm(settings), master_university_id, resolved
            )
        payload = {"status": "done", "report": report.model_dump()}
    except LLMRateLimitError as exc:
        payload = {"status": "failed", "error_class": "ai_quota", "error": str(exc)[:300]}
    except Exception as exc:
        payload = {"status": "failed", "error_class": "error", "error": str(exc)[:300]}
    try:
        await redis.set(key, json.dumps(payload), ex=_DISCOVERY_STATUS_TTL_SECONDS)
    finally:
        await redis.aclose()
        await engine.dispose()
    return payload


@celery_app.task(name="discover_university_courses")
def discover_university_courses(
    master_university_id: str, base_url: str | None = None
) -> dict[str, Any]:
    """Sitemap discovery as a task (not inline in the request: a big sitemap +
    AI classification would 504). Status lives in Redis, see discovery_status_key."""
    return asyncio.run(_run_discovery_with_fresh_engine(master_university_id, base_url))


async def _run_course_refresh_with_fresh_engine(run_id: int, task_id: str) -> dict[str, Any]:
    from app.services import refresh_engine
    from app.services.llm import get_structured_llm
    from app.services.page_fetch import HttpxPageFetcher

    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        async with HttpxPageFetcher() as fetcher:
            run = await refresh_engine.run_refresh(
                engine,
                settings,
                redis,
                fetcher,
                get_structured_llm(settings),
                run_id,
                task_id,
                slice_seconds=refresh_engine.REFRESH_SLICE_SECONDS,
            )
        return {
            "run_id": run.id,
            "status": run.status,
            "counts": run.counts,
            "requeue": run.status == "queued"
            and run.pause_reason == refresh_engine.SLICE_PAUSE_REASON,
        }
    finally:
        await redis.aclose()
        await engine.dispose()


@celery_app.task(name="run_course_refresh", bind=True)
def run_course_refresh(self: Any, run_id: int) -> dict[str, Any]:
    """Drives one durable refresh/ingest run; safe to enqueue again after any
    stop (the checkpoint is the item table)."""
    outcome = asyncio.run(_run_course_refresh_with_fresh_engine(run_id, self.request.id))
    if outcome.get("requeue"):
        # back of the line: anything queued meanwhile (a course-page search, a paste) runs first
        run_course_refresh.delay(run_id)
    return outcome


async def _resume_runs_with_fresh_engine() -> list[int]:
    from app.services import auto_update, refresh_engine

    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        resumed = await refresh_engine.resume_interrupted(engine, redis)
        for run_id in resumed:
            run_course_refresh.delay(run_id)
        await auto_update.rescrape_lost(engine, redis)
        return resumed
    finally:
        await redis.aclose()
        await engine.dispose()


@celery_app.task(name="resume_course_runs")
def resume_course_runs() -> list[int]:
    """Picks up runs stopped by a crash, a restart or an empty AI quota (a run
    still out of quota simply pauses again), and scrapes that got lost."""
    return asyncio.run(_resume_runs_with_fresh_engine())


celery_app.conf.beat_schedule = {
    "resume-course-runs": {"task": "resume_course_runs", "schedule": 5 * 60.0}
}


@worker_ready.connect
def _resume_after_restart(**_: Any) -> None:
    # after the 120s locks of a killed worker have expired
    resume_course_runs.apply_async(countdown=150)
