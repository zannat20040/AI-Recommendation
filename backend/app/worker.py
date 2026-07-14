"""Celery worker: `celery -A app.worker.celery_app worker` (or `make worker`).

Tasks are sync Celery entrypoints that run the async service pipeline via
asyncio.run with a per-task engine — the FastAPI lifespan clients are not
available in the worker process.
"""

import asyncio
from typing import Any

from celery import Celery
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import scraping

celery_app = Celery(
    "ai_recom",
    broker=get_settings().redis_url,
    backend=get_settings().redis_url,
)
celery_app.conf.task_track_started = True


async def _run_scrape_with_fresh_engine(master_university_id: str) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    try:
        report = await scraping.run_scrape(engine, settings, master_university_id)
        return report.model_dump()
    finally:
        await engine.dispose()


@celery_app.task(name="scrape_university")
def scrape_university(master_university_id: str) -> dict[str, Any]:
    """Scrape whitelisted URLs, stage chunks + embeddings, stage the metadata delta."""
    return asyncio.run(_run_scrape_with_fresh_engine(master_university_id))
