"""What the server's single worker is busy with, so an admin who sees a search
"waiting" can tell why without reading server logs."""

import json
from typing import Any

from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import scrape_lock
from app.services.refresh_engine import REFRESH_LOCK_KIND

# Celery's default queue is a Redis list with this name
CELERY_QUEUE_KEY = "celery"
DISCOVERY_KEY_PREFIX = "course_discovery:"

_ACTIVE_RUNS = text("""
    SELECT r.id, r.master_university_id, COALESCE(m.university_name, r.master_university_id),
           r.status, r.mode, EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - r.updated_at))
    FROM refresh_run r
    LEFT JOIN university_metadata m ON m.master_university_id = r.master_university_id
    WHERE r.status IN ('running', 'queued')
    ORDER BY r.updated_at
""")


class ActiveRun(BaseModel):
    run_id: int
    university_id: str
    university_name: str
    status: str
    mode: str
    minutes_since_activity: int
    # the run's lock is held: a worker is really driving it right now
    working_now: bool


class PendingSearch(BaseModel):
    university_id: str
    status: str


class WorkerStatus(BaseModel):
    jobs_in_line: int
    runs: list[ActiveRun]
    searches: list[PendingSearch]


async def worker_status(engine: AsyncEngine, redis: Redis) -> WorkerStatus:
    async with engine.connect() as conn:
        rows = (await conn.execute(_ACTIVE_RUNS)).all()
    runs = [
        ActiveRun(
            run_id=int(r[0]),
            university_id=str(r[1]),
            university_name=str(r[2]),
            status=str(r[3]),
            mode=str(r[4]),
            minutes_since_activity=int((r[5] or 0) // 60),
            working_now=bool(await scrape_lock.holder(redis, str(r[1]), kind=REFRESH_LOCK_KIND)),
        )
        for r in rows
    ]
    searches: list[PendingSearch] = []
    async for raw_key in redis.scan_iter(match=f"{DISCOVERY_KEY_PREFIX}*", count=100):
        key = raw_key.decode() if isinstance(raw_key, bytes) else str(raw_key)
        raw = await redis.get(key)
        state: dict[str, Any] = json.loads(raw) if raw else {}
        if state.get("status") in ("queued", "running"):
            searches.append(
                PendingSearch(
                    university_id=key.removeprefix(DISCOVERY_KEY_PREFIX), status=state["status"]
                )
            )
    return WorkerStatus(
        jobs_in_line=int(await redis.llen(CELERY_QUEUE_KEY)), runs=runs, searches=searches
    )
