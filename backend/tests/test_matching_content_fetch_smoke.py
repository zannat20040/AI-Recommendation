"""Smoke test: get_chunks_by_ids() against REAL Postgres -- confirms only
status='scraped' (live) chunks are ever returned as grounding content for
the reasoning call. Regression test for a real leak found this session:
flagged/staging chunks were returned unfiltered (their Pinecone vector is
never deleted on flag/supersede, only on a later Purge), so stale or
not-yet-live content could surface in a real student-facing recommendation.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services.matching_content_fetch import get_chunks_by_ids

pytestmark = pytest.mark.smoke


async def _seed_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Content Fetch Smoke University')"
            ),
            {"id": university_id},
        )


async def _seed_chunk(engine: AsyncEngine, university_id: str, status: str, text_body: str) -> int:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO university_chunks "
                    "(master_university_id, raw_chunked_data, status) "
                    "VALUES (:university_id, :raw_chunked_data, :status) "
                    "RETURNING chunk_id"
                ),
                {"university_id": university_id, "raw_chunked_data": text_body, "status": status},
            )
        ).one()
    return row.chunk_id


async def _cleanup_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


async def _scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-content-fetch-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)
        live_id = await _seed_chunk(engine, university_id, "scraped", "Live tuition fee text.")
        flagged_id = await _seed_chunk(engine, university_id, "flagged", "Stale, retired text.")
        staging_id = await _seed_chunk(engine, university_id, "staging", "Not-yet-live text.")

        result = await get_chunks_by_ids(engine, [live_id, flagged_id, staging_id])

        returned_ids = {chunk.chunk_id for chunk in result}
        assert returned_ids == {live_id}
    finally:
        await _cleanup_university(engine, university_id)


def test_get_chunks_by_ids_excludes_non_scraped_chunks_real_postgres() -> None:
    asyncio.run(_scenario())
