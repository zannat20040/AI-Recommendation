"""Celery worker: `celery -A app.worker.celery_app worker` (or `make worker`).

Tasks are sync Celery entrypoints that run the async service pipeline via
asyncio.run with a per-task engine — the FastAPI lifespan clients are not
available in the worker process.
"""

import asyncio
from typing import Any

from celery import Celery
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


async def _run_scrape_with_fresh_engine(master_university_id: str, task_id: str) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        report = await scraping.run_scrape(engine, settings, master_university_id)
        return report.model_dump()
    finally:
        # success or failure, the scrape lock must not outlive the task
        try:
            await scrape_lock.release(redis, master_university_id, task_id)
        finally:
            await redis.aclose()
            await engine.dispose()


@celery_app.task(name="scrape_university", bind=True)
def scrape_university(self: Any, master_university_id: str) -> dict[str, Any]:
    """Scrape whitelisted URLs, stage chunks + embeddings, stage the metadata delta."""
    return asyncio.run(_run_scrape_with_fresh_engine(master_university_id, self.request.id))


async def _run_cutover_with_fresh_engine(master_university_id: str, task_id: str) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        report = await cutover.run_cutover(engine, settings, master_university_id)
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
def cutover_university(self: Any, master_university_id: str) -> dict[str, Any]:
    """Atomically promote staging chunks (staging→scraped, scraped→flagged) and
    the newest staged metadata delta to the live row — one transaction."""
    return asyncio.run(_run_cutover_with_fresh_engine(master_university_id, self.request.id))
