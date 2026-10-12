"""Smoke test: scrape run progress/timing log (app/services/scrape_progress.py,
migration 5124349c4d23 + d6f72a05d253) against REAL Postgres -- start/begin/
end/finish, the JSONB stage-detail round trip (asyncpg's own "JSONB comes
back as str" gotcha, same one already on record for course_entries.fields),
the live-vs-historical read shape (current_stages while running, full
stages list once finished), and the real reason current_stages is a LIST:
two stages (chunk_and_tag and delta_check) now run concurrently in
run_scrape, so more than one must be able to be "current" at once without
either one clobbering the other's begin/end.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services import scrape_progress

pytestmark = pytest.mark.smoke


async def _seed_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Scrape Progress Smoke University')"
            ),
            {"id": university_id},
        )


async def _cleanup_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )


async def _scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-scrape-progress-smoke-{uuid4().hex[:8]}"
    task_id = uuid4().hex
    try:
        await _seed_university(engine, university_id)

        await scrape_progress.start_run(engine, university_id, task_id, "full")

        # live read while "running": no stages yet, nothing current either
        run = await scrape_progress.get_run(engine, task_id)
        assert run is not None
        assert run.status == "running"
        assert run.current_stages == []
        assert run.stages == []

        # live read mid-stage: current_stages has one entry, not yet in `stages`
        await scrape_progress.begin_stage(engine, task_id, "fetch_pages")
        run = await scrape_progress.get_run(engine, task_id)
        assert run is not None
        assert [s.stage for s in run.current_stages] == ["fetch_pages"]
        assert run.current_stages[0].label == "Fetching whitelist pages"
        assert run.current_stages[0].started_at is not None
        assert run.stages == []

        await scrape_progress.end_stage(
            engine, task_id, "fetch_pages", {"pages_scraped": 3, "pages_failed": 1}
        )
        run = await scrape_progress.get_run(engine, task_id)
        assert run is not None
        assert run.current_stages == []  # cleared once the stage ends
        assert len(run.stages) == 1
        finished_stage = run.stages[0]
        assert finished_stage.stage == "fetch_pages"
        assert finished_stage.duration_seconds >= 0
        # the JSONB round trip itself -- asyncpg returns this column as a
        # raw str, must come back as a real parsed dict here, not a string
        assert finished_stage.detail == {"pages_scraped": 3, "pages_failed": 1}

        # two stages genuinely concurrent -- chunk_and_tag and delta_check,
        # the real scenario this list-shaped column exists for: both begin
        # before either ends, and ending one must not disturb the other.
        await scrape_progress.begin_stage(engine, task_id, "chunk_and_tag")
        await scrape_progress.begin_stage(engine, task_id, "delta_check")
        run = await scrape_progress.get_run(engine, task_id)
        assert run is not None
        assert {s.stage for s in run.current_stages} == {"chunk_and_tag", "delta_check"}

        await scrape_progress.end_stage(engine, task_id, "delta_check", {"delta_fields": []})
        run = await scrape_progress.get_run(engine, task_id)
        assert run is not None
        # delta_check moved to the historical list; chunk_and_tag is still
        # genuinely running, untouched by delta_check's own end_stage call
        assert [s.stage for s in run.current_stages] == ["chunk_and_tag"]
        assert [s.stage for s in run.stages] == ["fetch_pages", "delta_check"]

        await scrape_progress.end_stage(engine, task_id, "chunk_and_tag", {"chunks_created": 42})
        run = await scrape_progress.get_run(engine, task_id)
        assert run is not None
        assert run.current_stages == []
        assert [s.stage for s in run.stages] == ["fetch_pages", "delta_check", "chunk_and_tag"]

        await scrape_progress.finish_run(engine, task_id, "success", result={"chunks_created": 42})
        run = await scrape_progress.get_run(engine, task_id)
        assert run is not None
        assert run.status == "success"
        assert run.finished_at is not None
        assert run.current_stages == []
        assert run.result == {"chunks_created": 42}

        # list_runs_for_university surfaces it, newest first
        runs = await scrape_progress.list_runs_for_university(engine, university_id)
        assert runs[0].task_id == task_id

        # a failed run records the error and never leaves a dangling current stage
        failed_task_id = uuid4().hex
        await scrape_progress.start_run(engine, university_id, failed_task_id, "selective")
        await scrape_progress.begin_stage(engine, failed_task_id, "pinecone_upsert")
        await scrape_progress.finish_run(
            engine, failed_task_id, "failed", error="Pinecone index unreachable"
        )
        failed_run = await scrape_progress.get_run(engine, failed_task_id)
        assert failed_run is not None
        assert failed_run.status == "failed"
        assert failed_run.error == "Pinecone index unreachable"
        assert failed_run.current_stages == []
    finally:
        await _cleanup_university(engine, university_id)
        await engine.dispose()


def test_scrape_progress_real_postgres() -> None:
    asyncio.run(_scenario())
