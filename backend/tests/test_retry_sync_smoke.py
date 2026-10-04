"""Smoke test: Retry Pinecone Sync (app/services/retry_sync.py) against REAL
Postgres and REAL Pinecone -- both the chunk and alumni retry actions,
success and every rejection case, including the mid-delete safety guard
(migration 2a3b3518eb8f) that is the whole reason retry_alumni_sync exists
as its own function rather than a blind "retry every orphaned row" loop.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head, plus a real
PINECONE_API_KEY.
"""

import asyncio
from uuid import uuid4

import pytest
from pinecone import Pinecone
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services.pinecone_status_sync import _fetch_vector_statuses_sync
from app.services.retry_sync import (
    AlumniNotRetryableError,
    AlumniProfileNotFoundError,
    ChunkNotFoundError,
    ChunkNotRetryableError,
    retry_alumni_sync,
    retry_chunk_sync,
)

pytestmark = pytest.mark.smoke


async def _seed_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Retry Sync Smoke University')"
            ),
            {"id": university_id},
        )


async def _seed_chunk(
    engine: AsyncEngine,
    university_id: str,
    status: str,
    pinecone_status: str,
    superseded: bool = False,
) -> int:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO university_chunks "
                    "(master_university_id, raw_chunked_data, status, pinecone_status, "
                    " superseded_at) "
                    "VALUES (:uid, 'Smoke test chunk content: fees are 10,000 GBP.', :status, "
                    " :pinecone_status, "
                    " CASE WHEN :superseded THEN CURRENT_TIMESTAMP ELSE NULL END) "
                    "RETURNING chunk_id"
                ),
                {
                    "uid": university_id,
                    "status": status,
                    "pinecone_status": pinecone_status,
                    "superseded": superseded,
                },
            )
        ).one()
    return row.chunk_id


async def _cleanup_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        # alumni_profiles.master_university_id has no ON DELETE CASCADE --
        # must clear those rows first or the university delete below hits a
        # real FK violation.
        await conn.execute(
            text("DELETE FROM alumni_profiles WHERE master_university_id = :id"),
            {"id": university_id},
        )
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )


def _delete_chunk_vector(settings, chunk_id: int) -> None:
    index = Pinecone(api_key=settings.pinecone_api_key).Index(settings.pinecone_university_index)
    index.delete(ids=[str(chunk_id)])


async def _chunk_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-retry-smoke-{uuid4().hex[:8]}"
    synced_chunk_id = None
    pending_staging_id = None
    try:
        await _seed_university(engine, university_id)

        # rejected: not found
        with pytest.raises(ChunkNotFoundError):
            await retry_chunk_sync(engine, settings, 999_999_999)

        # rejected: flagged (has a working remedy already -- re-scrape/Purge)
        flagged_id = await _seed_chunk(engine, university_id, "flagged", "orphaned")
        with pytest.raises(ChunkNotRetryableError):
            await retry_chunk_sync(engine, settings, flagged_id)

        # rejected: staging AND already superseded -- that's Purge's job
        # (admin_actions.py's _SELECT_PURGEABLE_CHUNKS), not a sync retry
        superseded_id = await _seed_chunk(
            engine, university_id, "staging", "orphaned", superseded=True
        )
        with pytest.raises(ChunkNotRetryableError):
            await retry_chunk_sync(engine, settings, superseded_id)

        # rejected: live but already synced (nothing to retry)
        synced_already_id = await _seed_chunk(engine, university_id, "scraped", "synced")
        with pytest.raises(ChunkNotRetryableError):
            await retry_chunk_sync(engine, settings, synced_already_id)

        # success: live + orphaned -- real embed + upsert
        synced_chunk_id = await _seed_chunk(engine, university_id, "scraped", "orphaned")
        report = await retry_chunk_sync(engine, settings, synced_chunk_id)
        assert report.success is True
        assert report.error is None

        async with engine.connect() as conn:
            pg_status = (
                await conn.execute(
                    text("SELECT pinecone_status FROM university_chunks WHERE chunk_id = :id"),
                    {"id": synced_chunk_id},
                )
            ).scalar_one()
        assert pg_status == "synced"

        # Real Pinecone metadata must read 'scraped', not the insert-time
        # default 'staging' -- this chunk is genuinely live, and cutover.py's
        # own confirmed-sync mechanism never leaves a live chunk's metadata
        # stale (real-verified this session: 0/1102 mismatches) -- this
        # retry path must not become the first thing that does.
        pinecone_status = _fetch_vector_statuses_sync(settings, [synced_chunk_id])
        assert pinecone_status[synced_chunk_id] == "scraped"

        # success: NOT-yet-superseded staging + orphaned -- real embed +
        # upsert (2026-10, real production incident: this exact state is
        # what blocks cutover's own completeness check for the WHOLE batch,
        # see cutover.py's _COUNT_ORPHANED_STAGING -- and Purge never
        # touches it since superseded_at is still NULL. This is the actual
        # admin-facing fix for that incident.)
        pending_staging_id = await _seed_chunk(engine, university_id, "staging", "orphaned")
        report = await retry_chunk_sync(engine, settings, pending_staging_id)
        assert report.success is True
        assert report.error is None

        async with engine.connect() as conn:
            pg_status = (
                await conn.execute(
                    text("SELECT pinecone_status FROM university_chunks WHERE chunk_id = :id"),
                    {"id": pending_staging_id},
                )
            ).scalar_one()
        assert pg_status == "synced"

        # Real Pinecone metadata must read 'staging' here -- this chunk is
        # genuinely still staging (not promoted by this retry), and
        # upsert_chunk_embeddings' own default metadata already writes
        # 'staging' correctly; the live-chunk 'scraped' patch must NOT
        # apply to this case.
        pinecone_status = _fetch_vector_statuses_sync(settings, [pending_staging_id])
        assert pinecone_status[pending_staging_id] == "staging"
    finally:
        if synced_chunk_id is not None:
            await asyncio.to_thread(_delete_chunk_vector, settings, synced_chunk_id)
        if pending_staging_id is not None:
            await asyncio.to_thread(_delete_chunk_vector, settings, pending_staging_id)
        await _cleanup_university(engine, university_id)
        await engine.dispose()


def test_retry_chunk_sync_real_postgres_and_pinecone() -> None:
    asyncio.run(_chunk_scenario())


def _delete_alumni_vector(settings, alumni_id: str) -> None:
    Pinecone(api_key=settings.pinecone_api_key).Index(settings.pinecone_alumni_index).delete(
        ids=[alumni_id]
    )


async def _seed_alumni(
    engine: AsyncEngine, university_id: str, alumni_id: str, pinecone_status: str, mid_delete: bool
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO alumni_profiles "
                "(alumni_id, master_university_id, enrolled_course, intake, degree_level, "
                " raw_success_story_text, pinecone_status, delete_initiated_at) "
                "VALUES (:aid, :uid, 'MSc Data Science', 'Sept 2026', 'MSc', "
                " 'A real success story for the retry-sync smoke test.', :pinecone_status, "
                " CASE WHEN :mid_delete THEN CURRENT_TIMESTAMP ELSE NULL END)"
            ),
            {
                "aid": alumni_id,
                "uid": university_id,
                "pinecone_status": pinecone_status,
                "mid_delete": mid_delete,
            },
        )


async def _alumni_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-retry-alumni-smoke-{uuid4().hex[:8]}"
    synced_alumni_id = None
    try:
        await _seed_university(engine, university_id)

        # rejected: not found
        with pytest.raises(AlumniProfileNotFoundError):
            await retry_alumni_sync(engine, settings, "alm-does-not-exist")

        # rejected: not orphaned (nothing to retry)
        already_synced_id = f"alm-retry-smoke-{uuid4().hex[:8]}"
        await _seed_alumni(engine, university_id, already_synced_id, "synced", mid_delete=False)
        with pytest.raises(AlumniNotRetryableError):
            await retry_alumni_sync(engine, settings, already_synced_id)

        # rejected: THE mid-delete safety guard -- orphaned AND
        # delete_initiated_at set must never be retried, or it would
        # resurrect a profile a right-to-erasure delete is removing.
        mid_delete_id = f"alm-retry-smoke-{uuid4().hex[:8]}"
        await _seed_alumni(engine, university_id, mid_delete_id, "orphaned", mid_delete=True)
        with pytest.raises(AlumniNotRetryableError):
            await retry_alumni_sync(engine, settings, mid_delete_id)

        # success: orphaned, NOT mid-delete -- real embed + upsert
        synced_alumni_id = f"alm-retry-smoke-{uuid4().hex[:8]}"
        await _seed_alumni(engine, university_id, synced_alumni_id, "orphaned", mid_delete=False)
        report = await retry_alumni_sync(engine, settings, synced_alumni_id)
        assert report.success is True
        assert report.error is None

        async with engine.connect() as conn:
            pg_status = (
                await conn.execute(
                    text("SELECT pinecone_status FROM alumni_profiles WHERE alumni_id = :id"),
                    {"id": synced_alumni_id},
                )
            ).scalar_one()
        assert pg_status == "synced"
    finally:
        if synced_alumni_id is not None:
            await asyncio.to_thread(_delete_alumni_vector, settings, synced_alumni_id)
        await _cleanup_university(engine, university_id)
        await engine.dispose()


def test_retry_alumni_sync_real_postgres_and_pinecone() -> None:
    asyncio.run(_alumni_scenario())
