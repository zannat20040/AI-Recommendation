"""Smoke test: scrape twice, then cutover — against real Postgres.

Pinecone is mocked; every database write is real. Proves the supersede
contract end to end: the second scrape marks the first batch's still-staging
chunks superseded (same transaction as the new inserts), and cutover promotes
ONLY the second batch — the first batch never reaches 'scraped'.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings, get_settings
from app.services import cutover
from app.services.scraping import ChunkSource, insert_staging_chunks

pytestmark = pytest.mark.smoke


def _source(content: str) -> ChunkSource:
    return ChunkSource(
        source_type="url",
        content=content,
        data_type="tuition_fees",
        source_url="https://x.ac.uk/fees",
    )


async def _seed(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Cutover Smoke University')"
            ),
            {"id": university_id},
        )
        await conn.execute(
            text(
                "INSERT INTO university_whitelist_urls (master_university_id, url, normalized_url) "
                "VALUES (:id, 'https://x.ac.uk/fees', 'x.ac.uk/fees')"
            ),
            {"id": university_id},
        )


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    try:
        await _seed(engine, university_id)

        # scrape #1 and scrape #2, no cutover in between
        first, first_superseded = await insert_staging_chunks(
            engine, university_id, [_source("Annual tuition is 15,000 GBP (2026 intake).")]
        )
        assert first_superseded == 0
        second, second_superseded = await insert_staging_chunks(
            engine, university_id, [_source("Annual tuition is 16,000 GBP (2027 intake).")]
        )
        assert second_superseded == len(first)  # scrape #2 retired scrape #1's batch

        pinecone_statuses: dict[int, str] = {}

        def fake_set_pinecone(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
            pinecone_statuses.update(statuses)

        monkeypatch.setattr("app.services.cutover._set_pinecone_status_sync", fake_set_pinecone)

        report = await cutover.run_cutover(engine, settings, university_id)

        assert report.success is True, report.error
        assert report.promoted_chunks == len(second)  # only the newest batch promoted
        promoted = {cid for cid, st in pinecone_statuses.items() if st == "scraped"}
        assert promoted == {chunk.chunk_id for chunk in second}
        assert not promoted & {chunk.chunk_id for chunk in first}

        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT chunk_id, status, superseded_at FROM university_chunks "
                        "WHERE master_university_id = :id"
                    ),
                    {"id": university_id},
                )
            ).all()
        by_id = {row.chunk_id: row for row in rows}
        for chunk in first:  # batch 1: still staging, marked superseded, never live
            assert by_id[chunk.chunk_id].status == "staging"
            assert by_id[chunk.chunk_id].superseded_at is not None
        for chunk in second:  # batch 2: live
            assert by_id[chunk.chunk_id].status == "scraped"
            assert by_id[chunk.chunk_id].superseded_at is None
    finally:
        # smoke-test data hygiene: cascade removes this test's chunks + whitelist rows
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": university_id},
            )
        await engine.dispose()


def test_cutover_promotes_only_the_newest_scrape_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_scenario(monkeypatch))
