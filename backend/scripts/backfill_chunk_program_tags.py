"""One-off backfill: Sprint 8 Part B's detected_program_tags for chunks that
predate the tagging pipeline (docs/roadmap.md). Future chunks are tagged at
insert time (app/services/scraping.py::insert_staging_chunks) -- this script
only covers rows that already existed before that change landed.

Operates entirely against university_chunks.raw_chunked_data, already
persisted in Postgres regardless of status (staging/scraped/flagged) or
Pinecone sync state -- no re-scrape needed. For each untagged, non-superseded
row: classify, UPDATE the Postgres column, and -- only when a live vector
actually exists (pinecone_status = 'synced') -- push the same tags into that
vector's Pinecone metadata via a metadata-only index.update (mirrors
cutover.py's _set_pinecone_status_sync; no re-embedding). Rows with
pinecone_status = 'orphaned' get the Postgres column populated only; the
existing purge-retry/consistency-scan path reconciles orphaned vectors
separately, untouched by this script.

Safe to re-run: only selects rows with detected_program_tags IS NULL, so an
interrupted run picks up where it left off.

Usage:
    python scripts/backfill_chunk_program_tags.py [--limit N]

--limit caps how many chunks this run processes (for a real small-batch
timing measurement before committing to the full backfill) -- omit for a
full run.
"""

import argparse
import asyncio
import time

from pinecone import Pinecone
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services.chunk_tagging import classify_chunk_programs_or_empty
from app.services.llm import get_structured_llm

# matches app/services/scraping.py::CHUNK_TAGGING_CONCURRENCY -- same
# free-tier-Gemini-key rate-limit reasoning applies here
CONCURRENCY = 5

_SELECT_UNTAGGED_CHUNKS = text("""
    SELECT chunk_id, raw_chunked_data, pinecone_status
    FROM university_chunks
    WHERE superseded_at IS NULL AND detected_program_tags IS NULL
    ORDER BY chunk_id
    LIMIT :limit
    """)

_SELECT_UNTAGGED_CHUNKS_FOR_UNIVERSITY = text("""
    SELECT chunk_id, raw_chunked_data, pinecone_status
    FROM university_chunks
    WHERE superseded_at IS NULL AND detected_program_tags IS NULL
      AND master_university_id = :master_university_id
    ORDER BY chunk_id
    LIMIT :limit
    """)

_UPDATE_CHUNK_TAGS = text("""
    UPDATE university_chunks SET detected_program_tags = :tags WHERE chunk_id = :chunk_id
    """)


def _update_pinecone_metadata_sync(settings, chunk_id: int, tags: list[str]) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_university_index)
    index.update(id=str(chunk_id), set_metadata={"detected_program_tags": tags})


async def _tag_one(
    engine, settings, llm, semaphore, chunk_id, raw_text, pinecone_status
) -> list[str]:
    async with semaphore:
        tags = await classify_chunk_programs_or_empty(llm, raw_text)
    async with engine.begin() as conn:
        await conn.execute(_UPDATE_CHUNK_TAGS, {"chunk_id": chunk_id, "tags": tags})
    if pinecone_status == "synced":
        await asyncio.to_thread(_update_pinecone_metadata_sync, settings, chunk_id, tags)
    return tags


async def run_backfill(limit: int | None, master_university_id: str | None = None) -> dict:
    """master_university_id scopes the run to one university -- normally
    unset (a full backfill), but also useful for a targeted re-run (e.g. a
    single university's rows failed and need retrying) without re-touching
    everything else already tagged."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    llm = get_structured_llm(settings)

    async with engine.connect() as conn:
        if master_university_id is not None:
            rows = (
                await conn.execute(
                    _SELECT_UNTAGGED_CHUNKS_FOR_UNIVERSITY,
                    {"limit": limit or 1_000_000, "master_university_id": master_university_id},
                )
            ).all()
        else:
            rows = (
                await conn.execute(_SELECT_UNTAGGED_CHUNKS, {"limit": limit or 1_000_000})
            ).all()

    semaphore = asyncio.Semaphore(CONCURRENCY)
    start = time.perf_counter()
    await asyncio.gather(
        *(
            _tag_one(
                engine,
                settings,
                llm,
                semaphore,
                row.chunk_id,
                row.raw_chunked_data,
                row.pinecone_status,
            )
            for row in rows
        )
    )
    elapsed_seconds = time.perf_counter() - start
    await engine.dispose()
    return {"chunks_tagged": len(rows), "elapsed_seconds": elapsed_seconds}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--university-id", type=str, default=None)
    args = parser.parse_args()
    result = asyncio.run(run_backfill(args.limit, master_university_id=args.university_id))
    print(result)
