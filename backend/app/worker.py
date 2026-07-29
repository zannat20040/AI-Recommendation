"""Celery worker: `celery -A app.worker.celery_app worker` (or `make worker`).

Tasks are sync Celery entrypoints that run the async service pipeline via
asyncio.run with a per-task engine — the FastAPI lifespan clients are not
available in the worker process.
"""

import asyncio
from typing import Any

from celery import Celery
from celery.result import AsyncResult
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import cutover, scrape_lock, scraping

celery_app = Celery(
    "ai_recom",
    broker=get_settings().redis_url,
    backend=get_settings().redis_url,
)
celery_app.conf.task_track_started = True

_TERMINAL_STATES = {"SUCCESS", "FAILURE", "REVOKED"}
_INSPECT_TIMEOUT_SECONDS = 2.0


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
    section_ids: list[int] | None,
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        report = await scraping.run_scrape(
            engine, settings, master_university_id, url_ids=url_ids, section_ids=section_ids
        )
        return report.model_dump()
    finally:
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
    section_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Scrape sources, stage chunks + embeddings, stage the metadata delta.

    url_ids/section_ids narrow the run to specific sources (per-item
    re-scrape); both None = full scrape of every active source.
    """
    return asyncio.run(
        _run_scrape_with_fresh_engine(master_university_id, self.request.id, url_ids, section_ids)
    )


async def _run_cutover_with_fresh_engine(
    master_university_id: str, task_id: str, verify_consistency: bool
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        report = await cutover.run_cutover(
            engine, settings, redis, master_university_id, verify_consistency=verify_consistency
        )
        return report.model_dump()
    finally:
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
