"""Scrape pipeline for the Celery task.

Pulls a university's active whitelisted URLs, scrapes each via Firecrawl,
chunks the content, and runs the delta-check LLM against the current
university_metadata row.

Write rules (see CLAUDE.md):
- New chunks are INSERTed with status='staging'. Live 'scraped' rows are never
  updated or deleted here — promotion/purge is a separate admin action.
- The metadata delta goes to university_metadata_staging, never to the live
  university_metadata row (cutover is Sprint 3).
- Chunk embeddings are upserted into the university Pinecone index with
  status='staging' in the vector metadata; the vector id is the chunk_id.
"""

import asyncio
from typing import Any

import httpx
from pinecone import Pinecone
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import metadata_delta, universities
from app.services.chunking import chunk_markdown
from app.services.data_tagging import suggest_data_type
from app.services.llm import get_structured_llm

FIRECRAWL_SCRAPE_TIMEOUT_SECONDS = 120.0


class ScrapeError(Exception):
    pass


class ScrapeNotConfiguredError(Exception):
    def __init__(self, missing: str) -> None:
        super().__init__(f"{missing} is not configured")


class StagedChunk(BaseModel):
    chunk_id: int
    source_url: str
    data_type: str | None
    raw_chunked_data: str


class ScrapeReport(BaseModel):
    master_university_id: str
    pages_scraped: int
    chunks_created: int
    chunk_ids: list[int]
    pinecone_upserted: bool
    delta_fields: list[str]
    staged_delta_id: int | None


_SELECT_ACTIVE_WHITELIST = text("""
    SELECT url FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id AND status = 'active'
    ORDER BY id
    """)

_SELECT_CURRENT_METADATA = text("""
    SELECT min_ielts_required, min_pte_required, min_ielts_equivalent_required,
           min_cgpa_required, moi_allowed, ielts_equivalent_allowed,
           average_tuition_fee_annual_gbp, average_living_cost_annual_gbp,
           scholarship_available, max_study_gap_years
    FROM university_metadata
    WHERE master_university_id = :master_university_id
    """)

_INSERT_STAGING_CHUNK = text("""
    INSERT INTO university_chunks
        (master_university_id, source_type, source_url, data_type, raw_chunked_data, status)
    VALUES
        (:master_university_id, 'url', :source_url, :data_type, :raw_chunked_data, 'staging')
    RETURNING chunk_id
    """)

_MARK_CHUNKS_ORPHANED = text("""
    UPDATE university_chunks SET pinecone_status = 'orphaned'
    WHERE chunk_id = ANY(:chunk_ids) AND status = 'staging'
    """)


async def fetch_page_markdown(settings: Settings, url: str) -> str:
    if not settings.firecrawl_api_key:
        raise ScrapeNotConfiguredError("FIRECRAWL_API_KEY")
    try:
        async with httpx.AsyncClient(timeout=FIRECRAWL_SCRAPE_TIMEOUT_SECONDS) as client:
            response = await client.post(
                f"{settings.firecrawl_base_url}/v1/scrape",
                json={"url": url, "formats": ["markdown"]},
                headers={"Authorization": f"Bearer {settings.firecrawl_api_key}"},
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise ScrapeError(f"Firecrawl scrape failed for {url}: {exc}") from exc
    markdown = response.json().get("data", {}).get("markdown")
    if not isinstance(markdown, str):
        raise ScrapeError(f"Firecrawl scrape returned no markdown for {url}")
    return markdown


async def insert_staging_chunks(
    engine: AsyncEngine, master_university_id: str, pages: list[tuple[str, str]]
) -> list[StagedChunk]:
    """Insert chunks for (url, markdown) pages — INSERT only, status='staging'."""
    staged: list[StagedChunk] = []
    async with engine.begin() as conn:
        for source_url, markdown in pages:
            data_type = suggest_data_type(source_url)
            for chunk_text in chunk_markdown(markdown):
                row = (
                    await conn.execute(
                        _INSERT_STAGING_CHUNK,
                        {
                            "master_university_id": master_university_id,
                            "source_url": source_url,
                            "data_type": data_type,
                            "raw_chunked_data": chunk_text,
                        },
                    )
                ).one()
                staged.append(
                    StagedChunk(
                        chunk_id=row.chunk_id,
                        source_url=source_url,
                        data_type=data_type,
                        raw_chunked_data=chunk_text,
                    )
                )
    return staged


def _upsert_vectors_sync(
    settings: Settings, master_university_id: str, chunks: list[StagedChunk]
) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    embeddings = pinecone.inference.embed(
        model=settings.pinecone_embed_model,
        inputs=[chunk.raw_chunked_data for chunk in chunks],
        parameters={"input_type": "passage", "truncate": "END"},
    )
    index = pinecone.Index(settings.pinecone_university_index)
    index.upsert(
        vectors=[
            {
                "id": str(chunk.chunk_id),  # chunk_id is reused as the vector id (schema.sql)
                "values": embedding.values,
                "metadata": {
                    "master_university_id": master_university_id,
                    "status": "staging",
                    "data_type": chunk.data_type or "",
                    "source_url": chunk.source_url,
                },
            }
            for chunk, embedding in zip(chunks, embeddings, strict=True)
        ]
    )


async def upsert_chunk_embeddings(
    settings: Settings, master_university_id: str, chunks: list[StagedChunk]
) -> None:
    if not settings.pinecone_api_key:
        raise ScrapeNotConfiguredError("PINECONE_API_KEY")
    await asyncio.to_thread(_upsert_vectors_sync, settings, master_university_id, chunks)


async def mark_chunks_orphaned(engine: AsyncEngine, chunk_ids: list[int]) -> None:
    async with engine.begin() as conn:
        await conn.execute(_MARK_CHUNKS_ORPHANED, {"chunk_ids": chunk_ids})


async def get_active_whitelist_urls(engine: AsyncEngine, master_university_id: str) -> list[str]:
    async with engine.connect() as conn:
        result = await conn.execute(
            _SELECT_ACTIVE_WHITELIST, {"master_university_id": master_university_id}
        )
        return list(result.scalars())


async def get_current_metadata(engine: AsyncEngine, master_university_id: str) -> dict[str, Any]:
    async with engine.connect() as conn:
        row = (
            (
                await conn.execute(
                    _SELECT_CURRENT_METADATA, {"master_university_id": master_university_id}
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise universities.UniversityNotFoundError(master_university_id)
    return dict(row)


async def run_scrape(
    engine: AsyncEngine, settings: Settings, master_university_id: str
) -> ScrapeReport:
    current = await get_current_metadata(engine, master_university_id)

    urls = await get_active_whitelist_urls(engine, master_university_id)
    if not urls:
        return ScrapeReport(
            master_university_id=master_university_id,
            pages_scraped=0,
            chunks_created=0,
            chunk_ids=[],
            pinecone_upserted=False,
            delta_fields=[],
            staged_delta_id=None,
        )

    markdowns = await asyncio.gather(*(fetch_page_markdown(settings, url) for url in urls))
    pages = list(zip(urls, markdowns, strict=True))

    chunks = await insert_staging_chunks(engine, master_university_id, pages)

    pinecone_upserted = True
    try:
        await upsert_chunk_embeddings(settings, master_university_id, chunks)
    except Exception:  # a Pinecone failure must not lose the staged chunks
        pinecone_upserted = False
        await mark_chunks_orphaned(engine, [chunk.chunk_id for chunk in chunks])

    combined_content = "\n\n".join(markdowns)
    llm = get_structured_llm(settings)
    extracted = await metadata_delta.extract_metadata(llm, current, combined_content)
    delta = metadata_delta.compute_metadata_delta(current, extracted)
    staged_delta_id = (
        await metadata_delta.store_staged_delta(engine, master_university_id, delta, llm.model)
        if delta
        else None
    )

    return ScrapeReport(
        master_university_id=master_university_id,
        pages_scraped=len(pages),
        chunks_created=len(chunks),
        chunk_ids=[chunk.chunk_id for chunk in chunks],
        pinecone_upserted=pinecone_upserted,
        delta_fields=sorted(delta),
        staged_delta_id=staged_delta_id,
    )
