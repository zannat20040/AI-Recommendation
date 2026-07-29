"""Smoke test: Sprint 8 Part B's one-off backfill script, against real Postgres.

Pinecone is mocked. Proves the real contract: untagged, non-superseded chunks
get classified and their detected_program_tags column updated; only chunks
with pinecone_status='synced' get a (mocked) Pinecone metadata push; a chunk
already tagged, or superseded, is left alone.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from scripts.backfill_chunk_program_tags import run_backfill

pytestmark = pytest.mark.smoke


async def _seed_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Backfill Smoke University')"
            ),
            {"id": university_id},
        )


async def _seed_chunk(
    engine: AsyncEngine,
    university_id: str,
    content: str,
    *,
    pinecone_status: str = "synced",
    detected_program_tags: list[str] | None = None,
    superseded: bool = False,
) -> int:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO university_chunks "
                    "(master_university_id, source_type, source_url, raw_chunked_data, "
                    " status, pinecone_status, detected_program_tags, superseded_at) "
                    "VALUES (:uid, 'url', 'https://x.ac.uk/fees', :content, 'scraped', "
                    " :pinecone_status, :tags, CASE WHEN :superseded THEN CURRENT_TIMESTAMP END) "
                    "RETURNING chunk_id"
                ),
                {
                    "uid": university_id,
                    "content": content,
                    "pinecone_status": pinecone_status,
                    "tags": detected_program_tags,
                    "superseded": superseded,
                },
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


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)
        synced_id = await _seed_chunk(
            engine, university_id, "MSc Data Science entry requirements.", pinecone_status="synced"
        )
        orphaned_id = await _seed_chunk(
            engine,
            university_id,
            "Halls of residence cost 6,000 GBP per year.",
            pinecone_status="orphaned",
        )
        already_tagged_id = await _seed_chunk(
            engine, university_id, "Already tagged content.", detected_program_tags=["MBA"]
        )
        superseded_id = await _seed_chunk(
            engine, university_id, "Superseded content, never backfilled.", superseded=True
        )

        classify_calls: list[str] = []

        async def fake_classify(llm: object, chunk_text: str) -> list[str]:
            classify_calls.append(chunk_text)
            return ["MSc Data Science"] if "Data Science" in chunk_text else []

        pinecone_updates: dict[int, list[str]] = {}

        def fake_pinecone_update(settings: object, chunk_id: int, tags: list[str]) -> None:
            pinecone_updates[chunk_id] = tags

        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags.classify_chunk_programs_or_empty", fake_classify
        )
        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags._update_pinecone_metadata_sync",
            fake_pinecone_update,
        )
        monkeypatch.setattr("scripts.backfill_chunk_program_tags.get_settings", lambda: settings)

        result = await run_backfill(limit=None, master_university_id=university_id)

        # only the two untagged, non-superseded rows were classified
        assert result["chunks_tagged"] == 2
        assert len(classify_calls) == 2

        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT chunk_id, detected_program_tags FROM university_chunks "
                        "WHERE master_university_id = :uid ORDER BY chunk_id"
                    ),
                    {"uid": university_id},
                )
            ).all()
        tags_by_id = {row.chunk_id: row.detected_program_tags for row in rows}

        assert tags_by_id[synced_id] == ["MSc Data Science"]
        assert tags_by_id[orphaned_id] == []
        assert tags_by_id[already_tagged_id] == ["MBA"]  # untouched -- not re-classified
        assert tags_by_id[superseded_id] is None  # untouched -- not backfilled

        # Pinecone metadata push only for the synced row
        assert pinecone_updates == {synced_id: ["MSc Data Science"]}
    finally:
        await _cleanup_university(engine, university_id)


def test_backfill_tags_untagged_chunks_and_only_pushes_pinecone_for_synced_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_scenario(monkeypatch))
