"""Smoke test: scrape pipeline SQL against real Postgres.

Firecrawl, Pinecone, and the delta-check LLM are mocked; every database write is real.
Proves the non-negotiables: new chunks land with status='staging', a
pre-existing live 'scraped' chunk is byte-for-byte untouched, and the metadata
delta goes to university_metadata_staging while the live university_metadata
row keeps its values.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
import json
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings, get_settings
from app.services.chunk_tagging import ChunkProgramTags
from app.services.llm import StructuredLLM
from app.services.metadata_delta import ExtractedUniversityMetadata
from app.services.scraping import run_scrape

pytestmark = pytest.mark.smoke

FEES_PAGE = "Annual tuition for international students is 15,000 GBP."


async def _seed(engine: AsyncEngine, university_id: str) -> int:
    async with engine.begin() as conn:
        await conn.execute(
            text("""
                INSERT INTO university_metadata
                    (master_university_id, university_name, min_ielts_required,
                     average_tuition_fee_annual_gbp)
                VALUES (:id, 'Scrape Smoke University', 6.0, 14000)
                """),
            {"id": university_id},
        )
        await conn.execute(
            text("""
                INSERT INTO university_whitelist_urls (master_university_id, url, normalized_url)
                VALUES (:id, 'https://x.ac.uk/fees', 'x.ac.uk/fees')
                """),
            {"id": university_id},
        )
        live = (
            await conn.execute(
                text("""
                    INSERT INTO university_chunks
                        (master_university_id, source_type, source_url, raw_chunked_data, status)
                    VALUES (:id, 'url', 'https://x.ac.uk/fees', 'LIVE SCRAPED CONTENT', 'scraped')
                    RETURNING chunk_id
                    """),
                {"id": university_id},
            )
        ).one()
    return int(live.chunk_id)


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    try:
        live_chunk_id = await _seed(engine, university_id)

        async def fake_fetch(settings: Settings, url: str) -> str:
            return FEES_PAGE

        async def fake_upsert(settings: Settings, university_id: str, chunks: list) -> None:
            return None

        class _FakeLLM:
            model = "fake-model"

            async def generate_structured(self, **kwargs: Any) -> Any:
                # Sprint 8 Part B's per-chunk tagging genuinely calls this
                # (unlike the delta check below, which is patched separately
                # and never reaches the real LLM at all).
                if kwargs["schema"] is ChunkProgramTags:
                    return ChunkProgramTags()
                raise AssertionError("extract_metadata is patched; the LLM is never called")

        def fake_get_llm(settings: Settings) -> StructuredLLM:
            return _FakeLLM()

        async def fake_extract(
            llm: StructuredLLM, current: dict[str, Any], content: str
        ) -> ExtractedUniversityMetadata:
            assert FEES_PAGE in content
            return ExtractedUniversityMetadata(average_tuition_fee_annual_gbp=15000)

        monkeypatch.setattr("app.services.scraping.fetch_page_markdown", fake_fetch)
        monkeypatch.setattr("app.services.scraping.upsert_chunk_embeddings", fake_upsert)
        monkeypatch.setattr("app.services.scraping.get_structured_llm", fake_get_llm)
        monkeypatch.setattr("app.services.metadata_delta.extract_metadata", fake_extract)

        report = await run_scrape(engine, settings, university_id)

        assert report.pages_scraped == 1
        assert report.chunks_created == 1
        assert report.pinecone_upserted is True
        assert report.delta_fields == ["average_tuition_fee_annual_gbp"]
        assert len(report.staged_delta_ids) == 1  # one row for the one proposed field

        async with engine.connect() as conn:
            # new chunk is staged, never 'scraped'
            new_rows = (
                await conn.execute(
                    text(
                        "SELECT status, pinecone_status, raw_chunked_data FROM university_chunks "
                        "WHERE chunk_id = ANY(:ids)"
                    ),
                    {"ids": report.chunk_ids},
                )
            ).all()
            assert [row.status for row in new_rows] == ["staging"]
            assert new_rows[0].raw_chunked_data == FEES_PAGE

            # the live scraped row is byte-for-byte untouched
            live = (
                await conn.execute(
                    text(
                        "SELECT status, raw_chunked_data FROM university_chunks "
                        "WHERE chunk_id = :id"
                    ),
                    {"id": live_chunk_id},
                )
            ).one()
            assert live.status == "scraped"
            assert live.raw_chunked_data == "LIVE SCRAPED CONTENT"

            # delta staged separately (one row for the one field); live metadata row unchanged
            staged = (
                await conn.execute(
                    text(
                        "SELECT field_name, proposed_changes FROM university_metadata_staging "
                        "WHERE id = :id"
                    ),
                    {"id": report.staged_delta_ids[0]},
                )
            ).one()
            assert staged.field_name == "average_tuition_fee_annual_gbp"
            proposed = staged.proposed_changes
            if isinstance(proposed, str):  # asyncpg may return JSONB as str or dict
                proposed = json.loads(proposed)
            assert proposed == {"current": 14000, "proposed": 15000}

            live_metadata = (
                await conn.execute(
                    text(
                        "SELECT average_tuition_fee_annual_gbp FROM university_metadata "
                        "WHERE master_university_id = :id"
                    ),
                    {"id": university_id},
                )
            ).one()
            assert live_metadata.average_tuition_fee_annual_gbp == 14000
    finally:
        # smoke-test data hygiene: cascade removes this test's chunks + whitelist row
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": university_id},
            )
        await engine.dispose()


def test_scrape_pipeline_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_scenario(monkeypatch))
