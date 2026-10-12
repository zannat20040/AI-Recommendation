"""Per-run scrape progress/timing log (scrape_run_log, migration 5124349c4d23).

Real production report (2026-10): a specific university's scrape felt slow,
with no way for an admin to see WHERE the time went (fetching pages,
chunking+tagging, Pinecone upsert, the delta check) short of SSH/container
log access. scraping.run_scrape already has four natural stage boundaries
(see its own docstring/body) -- this module just records entry/exit of each
one directly against Postgres, written by run_scrape itself (task_id is
optional there specifically so tests that call it with engine=None stay
untouched).

Two read shapes from the same rows:
- live: current_stages (a JSONB list, migration d6f72a05d253 -- more than
  one stage can genuinely be in flight at once now that chunk_and_tag and
  delta_check run concurrently, see run_scrape's own docstring) tells an
  admin which stage(s) a scrape is on right now, and for how long.
- historical: stages (JSONB, one completed-stage object appended per
  finished stage) gives the per-stage duration breakdown for any past run,
  so a run that already finished slowly can still be diagnosed.

Never on the hot path of anything else -- a failure writing a progress row
must never fail the scrape itself, so every write here is best-effort from
the caller's point of view (run_scrape awaits these directly since they're
cheap single-row writes, but a real failure here is not treated as the
scrape itself failing by its own caller).
"""

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

STAGE_LABELS: dict[str, str] = {
    "fetch_pages": "Fetching whitelist pages",
    "chunk_and_tag": "Chunking + program tagging",
    "pinecone_upsert": "Embedding + Pinecone upsert",
    "delta_check": "Fact-check delta extraction",
}


class StageEvent(BaseModel):
    stage: str
    label: str
    started_at: datetime
    finished_at: datetime
    duration_seconds: float
    detail: dict[str, Any] = {}


class CurrentStage(BaseModel):
    stage: str
    label: str
    started_at: datetime


class ScrapeRun(BaseModel):
    id: int
    task_id: str
    master_university_id: str
    scrape_type: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    current_stages: list[CurrentStage]
    stages: list[StageEvent]
    error: str | None
    result: dict[str, Any] | None


_START_RUN = text("""
    INSERT INTO scrape_run_log (task_id, master_university_id, scrape_type)
    VALUES (:task_id, :master_university_id, :scrape_type)
    ON CONFLICT (task_id) DO NOTHING
    """)

_BEGIN_STAGE = text("""
    UPDATE scrape_run_log
    SET current_stages = current_stages || jsonb_build_array(jsonb_build_object(
            'stage', CAST(:stage AS TEXT),
            'label', CAST(:label AS TEXT),
            'started_at', CURRENT_TIMESTAMP
        ))
    WHERE task_id = :task_id
    """)

# Two or more stages can be in flight at once (chunk_and_tag and
# delta_check now run concurrently) -- this looks up THIS stage's own
# started_at from current_stages by name (never assumes it's the only
# entry), removes just that entry, and appends the completed stage to
# `stages`, duration computed entirely server-side off that looked-up
# started_at (no client-clock involvement). jsonb has no native timestamp
# type, so started_at round-trips through text (`->>`) and back
# (`::timestamp`) -- lossless for a value this module itself just wrote
# via jsonb_build_object above.
_END_STAGE = text("""
    WITH current_match AS (
        SELECT
            (SELECT elem FROM jsonb_array_elements(current_stages) elem
             WHERE elem->>'stage' = :stage LIMIT 1) AS matched,
            COALESCE(
                (SELECT jsonb_agg(elem) FROM jsonb_array_elements(current_stages) elem
                 WHERE elem->>'stage' != :stage),
                '[]'::jsonb
            ) AS remaining
        FROM scrape_run_log WHERE task_id = :task_id
    )
    UPDATE scrape_run_log
    SET current_stages = current_match.remaining,
        stages = scrape_run_log.stages || jsonb_build_object(
            'stage', CAST(:stage AS TEXT),
            'label', CAST(:label AS TEXT),
            'started_at', (current_match.matched->>'started_at')::timestamp,
            'finished_at', CURRENT_TIMESTAMP,
            'duration_seconds', EXTRACT(
                EPOCH FROM (CURRENT_TIMESTAMP - (current_match.matched->>'started_at')::timestamp)
            ),
            'detail', CAST(:detail AS JSONB)
        )
    FROM current_match
    WHERE scrape_run_log.task_id = :task_id
    """)

_FINISH_RUN = text("""
    UPDATE scrape_run_log
    SET status = :status, finished_at = CURRENT_TIMESTAMP,
        result = CAST(:result AS JSONB), error = :error,
        current_stages = '[]'::jsonb
    WHERE task_id = :task_id
    """)

_SELECT_RUN_COLUMNS = """
    id, task_id, master_university_id, scrape_type, status, started_at,
    finished_at, current_stages, stages, error, result
    """

_SELECT_RUN_BY_TASK_ID = text(f"""
    SELECT {_SELECT_RUN_COLUMNS} FROM scrape_run_log WHERE task_id = :task_id
    """)

_SELECT_RUNS_FOR_UNIVERSITY = text(f"""
    SELECT {_SELECT_RUN_COLUMNS} FROM scrape_run_log
    WHERE master_university_id = :master_university_id
    ORDER BY started_at DESC
    LIMIT :limit
    """)


def _parse_jsonb(raw: Any) -> Any:
    # asyncpg returns JSONB columns as a raw str, not a parsed value --
    # same gotcha already on record for course_entries.fields.
    return json.loads(raw) if isinstance(raw, str) else raw


def _row_to_run(row: Any) -> ScrapeRun:
    return ScrapeRun(
        id=row.id,
        task_id=row.task_id,
        master_university_id=row.master_university_id,
        scrape_type=row.scrape_type,
        status=row.status,
        started_at=row.started_at,
        finished_at=row.finished_at,
        current_stages=[CurrentStage(**stage) for stage in _parse_jsonb(row.current_stages)],
        stages=[StageEvent(**event) for event in _parse_jsonb(row.stages)],
        error=row.error,
        result=_parse_jsonb(row.result) if row.result is not None else None,
    )


async def start_run(
    engine: AsyncEngine, master_university_id: str, task_id: str, scrape_type: str
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _START_RUN,
            {
                "task_id": task_id,
                "master_university_id": master_university_id,
                "scrape_type": scrape_type,
            },
        )


async def begin_stage(engine: AsyncEngine, task_id: str, stage: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _BEGIN_STAGE,
            {"task_id": task_id, "stage": stage, "label": STAGE_LABELS.get(stage, stage)},
        )


async def end_stage(
    engine: AsyncEngine, task_id: str, stage: str, detail: dict[str, Any] | None = None
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _END_STAGE,
            {
                "task_id": task_id,
                "stage": stage,
                "label": STAGE_LABELS.get(stage, stage),
                "detail": json.dumps(detail or {}, default=str),
            },
        )


async def finish_run(
    engine: AsyncEngine,
    task_id: str,
    status: str,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _FINISH_RUN,
            {
                "task_id": task_id,
                "status": status,
                "result": json.dumps(result, default=str) if result is not None else None,
                "error": error,
            },
        )


async def get_run(engine: AsyncEngine, task_id: str) -> ScrapeRun | None:
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_RUN_BY_TASK_ID, {"task_id": task_id})).first()
    return _row_to_run(row) if row is not None else None


async def list_runs_for_university(
    engine: AsyncEngine, master_university_id: str, limit: int = 20
) -> list[ScrapeRun]:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                _SELECT_RUNS_FOR_UNIVERSITY,
                {"master_university_id": master_university_id, "limit": limit},
            )
        ).all()
    return [_row_to_run(row) for row in rows]
