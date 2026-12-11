"""Scrape pipeline for the Celery task.

Pulls a university's active whitelisted URLs and selected PDF sections,
scrapes each URL via Firecrawl, chunks all content (branching on source_type:
url | pdf), and runs the delta-check LLM against the current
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
import logging
from typing import Any, Literal

import httpx
from pinecone import Pinecone
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import metadata_delta, scrape_progress, universities
from app.services.chunk_tagging import CHUNK_TAGGING_BATCH_SIZE, classify_chunk_programs_batch
from app.services.chunking import chunk_markdown, strip_link_targets
from app.services.data_tagging import suggest_data_type
from app.services.gemini_embed import EMBED_TASK_DOCUMENT, get_embedder
from app.services.llm import LLMRateLimitError, StructuredLLM, get_structured_llm

logger = logging.getLogger(__name__)

FIRECRAWL_SCRAPE_TIMEOUT_SECONDS = 120.0
FIRECRAWL_TRANSIENT_STATUSES = {408, 429, 500, 502, 503, 504}
FIRECRAWL_RETRY_WAITS_SECONDS = (2.0, 5.0)  # waits between the 3 total attempts
# 2026-10: embedding moved from Pinecone's hosted multilingual-e5-large
# inference to Gemini (app/services/gemini_embed.py, see its own docstring
# for why). This batch size is kept conservative -- unlike the old hard
# 96-inputs-per-request Pinecone limit it replaces, Gemini's own per-call
# batch ceiling for gemini-embedding-001 isn't documented as precisely, so
# this stays well under any plausible limit rather than assuming Pinecone's
# old number still applies.
EMBED_BATCH_SIZE = 32
# Bounds how many chunk-tagging calls are simultaneously IN FLIGHT (mostly to
# avoid spawning 70+ pending coroutines/connections at once for a large
# university). This is NOT the real rate limit -- 71 calls at concurrency=5
# still fired 71 calls within minutes and hit real 429s (2026-08-05 incident:
# Aarhus University). The actual calls-per-minute pacing now lives in
# app.services.llm's shared AsyncSlidingWindowRateLimiter, which every
# GeminiStructuredLLM call goes through regardless of call site -- this
# semaphore and that limiter are complementary, not redundant.
CHUNK_TAGGING_CONCURRENCY = 5


class ScrapeError(Exception):
    pass


class ScrapeNotConfiguredError(Exception):
    def __init__(self, missing: str) -> None:
        super().__init__(f"{missing} is not configured")


class ChunkSource(BaseModel):
    """One piece of content to chunk — a whole scraped page, a whole PDF's
    extracted text (chunking is deferred to scrape time, mirroring a URL's
    own page-then-chunk order exactly), or (Sprint 9, Excel bootstrap-import)
    a narrative blob built from an imported Excel row. "excel" sets neither
    source_url nor pdf_id -- there is no scraped page or uploaded file
    behind it."""

    source_type: Literal["url", "pdf", "excel"]
    content: str
    data_type: str | None = None
    source_url: str | None = None  # set when source_type = url
    pdf_id: str | None = None  # set when source_type = pdf


class StagedChunk(BaseModel):
    chunk_id: int
    source_type: Literal["url", "pdf", "excel"] = "url"
    source_url: str | None = None
    pdf_id: str | None = None
    data_type: str | None
    raw_chunked_data: str
    detected_program_tags: list[str] = []


class ScrapeReport(BaseModel):
    master_university_id: str
    pages_scraped: int  # pages fetched successfully
    pages_failed: int = 0  # pages that failed after retries; marked last_scrape_error
    failed_urls: list[str] = []
    pdfs_chunked: int = 0  # active PDFs whose extracted text went through chunking
    chunks_superseded: int = 0  # previous batch's staging chunks replaced by this run
    chunks_created: int
    chunk_ids: list[int]
    pinecone_upserted: bool
    delta_fields: list[str]
    staged_delta_ids: list[int]  # one university_metadata_staging row id per proposed field
    # non-empty = delta check failed after retries; staged_delta_ids then holds
    # the single row id recording the failure (field_name IS NULL on that row)
    delta_check_error: str | None = None
    # non-null = the Pinecone embed/upsert call raised; pinecone_upserted is
    # then False and every chunk in chunk_ids was marked orphaned. This is a
    # raw (truncated) exception message, not a curated user-facing string.
    pinecone_error: str | None = None


_SELECT_ACTIVE_WHITELIST = text("""
    SELECT url FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id AND status = 'active'
    ORDER BY id
    """)

_SELECT_ACTIVE_WHITELIST_BY_IDS = text("""
    SELECT url FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id AND status = 'active'
      AND id = ANY(:url_ids)
    ORDER BY id
    """)

# selective-scrape validation: which of the requested ids are real, active
# sources of this university (the endpoint 422s on any that are not)
_SELECT_VALID_URL_IDS = text("""
    SELECT id FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id AND status = 'active'
      AND id = ANY(:url_ids)
    """)

_SELECT_VALID_PDF_IDS = text("""
    SELECT pdf_id FROM university_pdf_sources
    WHERE master_university_id = :master_university_id AND status = 'active'
      AND pdf_id = ANY(:pdf_ids)
    """)

_SELECT_CURRENT_METADATA = text("""
    SELECT min_ielts_required, min_pte_required, min_ielts_equivalent_required,
           min_cgpa_required, moi_allowed, ielts_equivalent_allowed,
           average_tuition_fee_annual_gbp, average_living_cost_annual_gbp,
           scholarship_available, max_study_gap_years
    FROM university_metadata
    WHERE master_university_id = :master_university_id
    """)

# a new full scrape replaces the previous still-staging batch: superseded
# chunks keep status='staging' (vocabulary unchanged) but are excluded from
# cutover
_SUPERSEDE_PREVIOUS_STAGING = text("""
    UPDATE university_chunks SET superseded_at = CURRENT_TIMESTAMP
    WHERE master_university_id = :master_university_id
      AND status = 'staging' AND superseded_at IS NULL
    """)

# a SELECTIVE scrape replaces only the re-scraped sources' staging chunks —
# every other source's pending batch stays intact and promotable
_SUPERSEDE_STAGING_FOR_URLS = text("""
    UPDATE university_chunks SET superseded_at = CURRENT_TIMESTAMP
    WHERE master_university_id = :master_university_id
      AND source_type = 'url' AND source_url = ANY(:urls)
      AND status = 'staging' AND superseded_at IS NULL
    """)

_SUPERSEDE_STAGING_FOR_PDFS = text("""
    UPDATE university_chunks SET superseded_at = CURRENT_TIMESTAMP
    WHERE master_university_id = :master_university_id
      AND source_type = 'pdf' AND pdf_id = ANY(:pdf_ids)
      AND status = 'staging' AND superseded_at IS NULL
    """)

_INSERT_STAGING_CHUNK = text("""
    INSERT INTO university_chunks
        (master_university_id, source_type, source_url, pdf_id,
         data_type, raw_chunked_data, detected_program_tags, status)
    VALUES
        (:master_university_id, :source_type, :source_url, :pdf_id,
         :data_type, :raw_chunked_data, :detected_program_tags, 'staging')
    RETURNING chunk_id
    """)

_SELECT_ACTIVE_PDFS = text("""
    SELECT pdf_id, extracted_text FROM university_pdf_sources
    WHERE master_university_id = :master_university_id AND status = 'active'
    ORDER BY pdf_id
    """)

_SELECT_ACTIVE_PDFS_BY_IDS = text("""
    SELECT pdf_id, extracted_text FROM university_pdf_sources
    WHERE master_university_id = :master_university_id AND status = 'active'
      AND pdf_id = ANY(:pdf_ids)
    ORDER BY pdf_id
    """)

_MARK_CHUNKS_ORPHANED = text("""
    UPDATE university_chunks SET pinecone_status = 'orphaned'
    WHERE chunk_id = ANY(:chunk_ids) AND status = 'staging'
    """)

_SET_URL_SCRAPE_ERROR = text("""
    UPDATE university_whitelist_urls SET last_scrape_error = :error
    WHERE master_university_id = :master_university_id AND url = :url
    """)

_CLEAR_URL_SCRAPE_ERROR = text("""
    UPDATE university_whitelist_urls SET last_scrape_error = NULL
    WHERE master_university_id = :master_university_id AND url = ANY(:urls)
    """)


def _is_transient_firecrawl_error(exc: httpx.HTTPError) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in FIRECRAWL_TRANSIENT_STATUSES
    return isinstance(exc, httpx.TransportError)  # timeouts, resets, DNS blips


async def fetch_page_markdown(settings: Settings, url: str) -> str:
    if not settings.firecrawl_api_key:
        raise ScrapeNotConfiguredError("FIRECRAWL_API_KEY")
    async with httpx.AsyncClient(timeout=FIRECRAWL_SCRAPE_TIMEOUT_SECONDS) as client:
        for wait in (*FIRECRAWL_RETRY_WAITS_SECONDS, None):
            try:
                response = await client.post(
                    f"{settings.firecrawl_base_url}/v1/scrape",
                    json={"url": url, "formats": ["markdown"]},
                    headers={"Authorization": f"Bearer {settings.firecrawl_api_key}"},
                )
                response.raise_for_status()
                break
            except httpx.HTTPError as exc:
                if wait is None or not _is_transient_firecrawl_error(exc):
                    raise ScrapeError(f"Firecrawl scrape failed for {url}: {exc}") from exc
                await asyncio.sleep(wait)
    markdown = response.json().get("data", {}).get("markdown")
    if not isinstance(markdown, str):
        raise ScrapeError(f"Firecrawl scrape returned no markdown for {url}")
    return markdown


async def _classify_chunks_bounded(llm: StructuredLLM, chunk_texts: list[str]) -> list[list[str]]:
    """Program-tag every chunk text, grouped into CHUNK_TAGGING_BATCH_SIZE-
    sized batches (one LLM call tags up to 8 chunks at once -- see
    chunk_tagging.py's own module docstring for why: this is the real fix
    for a PDF-heavy university's scrape taking 10-20+ minutes, since it cuts
    the NUMBER of calls against the shared, deliberately-paced Gemini rate
    limiter), batches run concurrently bounded by CHUNK_TAGGING_CONCURRENCY
    (Sprint 8 Part B). Runs entirely before the DB transaction below, since
    classification only needs each chunk's own text, never a DB connection.
    Order matches chunk_texts (batches are built from and reassembled back
    into the original order; asyncio.gather preserves input order
    regardless of completion order)."""
    batches = [
        chunk_texts[i : i + CHUNK_TAGGING_BATCH_SIZE]
        for i in range(0, len(chunk_texts), CHUNK_TAGGING_BATCH_SIZE)
    ]
    semaphore = asyncio.Semaphore(CHUNK_TAGGING_CONCURRENCY)

    async def _one_batch(batch: list[str]) -> list[list[str]]:
        async with semaphore:
            return await classify_chunk_programs_batch(llm, batch)

    batch_results = await asyncio.gather(*(_one_batch(batch) for batch in batches))
    return [tags for batch_tags in batch_results for tags in batch_tags]


async def insert_staging_chunks(
    engine: AsyncEngine,
    llm: StructuredLLM,
    master_university_id: str,
    sources: list[ChunkSource],
    replace_whole_batch: bool = True,
) -> tuple[list[StagedChunk], int]:
    """Chunk each source's content, tag each chunk with the program(s) it
    discusses (Sprint 8 Part B), and INSERT the chunks — status='staging' only.

    Superseding happens in the SAME transaction as the inserts. A full scrape
    (replace_whole_batch=True) retires the university's entire previous
    still-staging batch. A selective scrape retires only the staging chunks of
    the sources actually in `sources` (i.e. the ones that fetched
    successfully) — a selected URL that failed keeps its old staging chunks,
    and unselected sources keep their pending batch untouched.

    Tagging runs BEFORE the transaction opens: it's pure LLM classification
    against each chunk's own text, no DB connection needed, and doing it
    concurrently (_classify_chunks_bounded) up front means the transaction
    itself stays exactly as fast as before this change -- only sequential
    per-row INSERTs happen inside it, same as always.
    """
    chunked: list[tuple[ChunkSource, str]] = [
        (source, chunk_text) for source in sources for chunk_text in chunk_markdown(source.content)
    ]
    all_tags = await _classify_chunks_bounded(llm, [chunk_text for _, chunk_text in chunked])

    staged: list[StagedChunk] = []
    async with engine.begin() as conn:
        if replace_whole_batch:
            superseded = (
                await conn.execute(
                    _SUPERSEDE_PREVIOUS_STAGING, {"master_university_id": master_university_id}
                )
            ).rowcount
        else:
            superseded = 0
            replaced_urls = [s.source_url for s in sources if s.source_type == "url"]
            replaced_pdfs = [s.pdf_id for s in sources if s.source_type == "pdf"]
            if replaced_urls:
                superseded += (
                    await conn.execute(
                        _SUPERSEDE_STAGING_FOR_URLS,
                        {"master_university_id": master_university_id, "urls": replaced_urls},
                    )
                ).rowcount
            if replaced_pdfs:
                superseded += (
                    await conn.execute(
                        _SUPERSEDE_STAGING_FOR_PDFS,
                        {"master_university_id": master_university_id, "pdf_ids": replaced_pdfs},
                    )
                ).rowcount
        for (source, chunk_text), tags in zip(chunked, all_tags, strict=True):
            row = (
                await conn.execute(
                    _INSERT_STAGING_CHUNK,
                    {
                        "master_university_id": master_university_id,
                        "source_type": source.source_type,
                        "source_url": source.source_url,
                        "pdf_id": source.pdf_id,
                        "data_type": source.data_type,
                        "raw_chunked_data": chunk_text,
                        "detected_program_tags": tags,
                    },
                )
            ).one()
            staged.append(
                StagedChunk(
                    chunk_id=row.chunk_id,
                    source_type=source.source_type,
                    source_url=source.source_url,
                    pdf_id=source.pdf_id,
                    data_type=source.data_type,
                    raw_chunked_data=chunk_text,
                    detected_program_tags=tags,
                )
            )
    return staged, superseded


async def get_pdf_sources_for_scrape(
    engine: AsyncEngine, master_university_id: str, pdf_ids: list[str] | None = None
) -> list[ChunkSource]:
    """Active PDFs' extracted text, ready for the chunking pipeline --
    mirrors get_active_whitelist_urls() exactly. One ChunkSource per whole
    PDF (chunk_markdown splits it inside insert_staging_chunks, same as a
    URL's whole-page markdown); pdf_ids narrows to specific PDFs (selective
    scrape), None = all. data_type is None -- a PDF has no path to derive a
    category from the way a URL does, same as any URL whose own path
    doesn't match a known category."""
    params: dict[str, Any] = {"master_university_id": master_university_id}
    statement = _SELECT_ACTIVE_PDFS
    if pdf_ids is not None:
        statement = _SELECT_ACTIVE_PDFS_BY_IDS
        params["pdf_ids"] = pdf_ids
    async with engine.connect() as conn:
        rows = (await conn.execute(statement, params)).mappings().all()
    return [
        ChunkSource(
            source_type="pdf",
            content=row["extracted_text"],
            data_type=None,
            pdf_id=row["pdf_id"],
        )
        for row in rows
    ]


def _vector_metadata(master_university_id: str, chunk: StagedChunk) -> dict[str, str | list[str]]:
    metadata: dict[str, str | list[str]] = {
        "master_university_id": master_university_id,
        "status": "staging",
        "data_type": chunk.data_type or "",
        "source_type": chunk.source_type,
        "detected_program_tags": chunk.detected_program_tags,
    }
    # Pinecone metadata values can't be null — set only the branch that applies.
    # "excel" sets neither: an imported row has no source_url or pdf_id behind it.
    if chunk.source_type == "url":
        metadata["source_url"] = chunk.source_url or ""
    elif chunk.source_type == "pdf":
        metadata["pdf_id"] = chunk.pdf_id or ""
    return metadata


def _upsert_vectors_sync(
    settings: Settings,
    master_university_id: str,
    chunks: list[StagedChunk],
    vectors: list[list[float]],
) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_university_index)
    index.upsert(
        vectors=[
            {
                "id": str(chunk.chunk_id),  # chunk_id is reused as the vector id (schema.sql)
                "values": values,
                "metadata": _vector_metadata(master_university_id, chunk),
            }
            for chunk, values in zip(chunks, vectors, strict=True)
        ]
    )


async def upsert_chunk_embeddings(
    settings: Settings, master_university_id: str, chunks: list[StagedChunk]
) -> None:
    if not settings.pinecone_api_key:
        raise ScrapeNotConfiguredError("PINECONE_API_KEY")
    embedder = get_embedder(settings)
    for start in range(0, len(chunks), EMBED_BATCH_SIZE):
        batch = chunks[start : start + EMBED_BATCH_SIZE]
        vectors = await embedder.embed_batch(
            [chunk.raw_chunked_data for chunk in batch], task_type=EMBED_TASK_DOCUMENT
        )
        await asyncio.to_thread(
            _upsert_vectors_sync, settings, master_university_id, batch, vectors
        )


async def mark_chunks_orphaned(engine: AsyncEngine, chunk_ids: list[int]) -> None:
    async with engine.begin() as conn:
        await conn.execute(_MARK_CHUNKS_ORPHANED, {"chunk_ids": chunk_ids})


async def record_page_outcomes(
    engine: AsyncEngine,
    master_university_id: str,
    succeeded_urls: list[str],
    failed_pages: dict[str, str],
) -> None:
    """Mark failed URLs retry-needed (last_scrape_error) and clear recovered ones."""
    async with engine.begin() as conn:
        if succeeded_urls:
            await conn.execute(
                _CLEAR_URL_SCRAPE_ERROR,
                {"master_university_id": master_university_id, "urls": succeeded_urls},
            )
        for url, error in failed_pages.items():
            await conn.execute(
                _SET_URL_SCRAPE_ERROR,
                {"master_university_id": master_university_id, "url": url, "error": error},
            )


async def get_active_whitelist_urls(
    engine: AsyncEngine, master_university_id: str, url_ids: list[int] | None = None
) -> list[str]:
    """Active whitelist URLs; url_ids narrows to specific rows (selective scrape)."""
    params: dict[str, Any] = {"master_university_id": master_university_id}
    statement = _SELECT_ACTIVE_WHITELIST
    if url_ids is not None:
        statement = _SELECT_ACTIVE_WHITELIST_BY_IDS
        params["url_ids"] = url_ids
    async with engine.connect() as conn:
        result = await conn.execute(statement, params)
        return list(result.scalars())


async def find_missing_source_ids(
    engine: AsyncEngine,
    master_university_id: str,
    url_ids: list[int] | None,
    pdf_ids: list[str] | None,
) -> tuple[list[int], list[str]]:
    """(unknown url ids, unknown pdf ids) — requested ids that are not
    active sources of this university. Used by the endpoint to 422 before
    enqueueing a selective scrape."""
    missing_urls: list[int] = []
    missing_pdfs: list[str] = []
    async with engine.connect() as conn:
        if url_ids:
            found_urls = set(
                (
                    await conn.execute(
                        _SELECT_VALID_URL_IDS,
                        {"master_university_id": master_university_id, "url_ids": url_ids},
                    )
                ).scalars()
            )
            missing_urls = sorted(set(url_ids) - found_urls)
        if pdf_ids:
            found_pdfs = set(
                (
                    await conn.execute(
                        _SELECT_VALID_PDF_IDS,
                        {"master_university_id": master_university_id, "pdf_ids": pdf_ids},
                    )
                ).scalars()
            )
            missing_pdfs = sorted(set(pdf_ids) - found_pdfs)
    return missing_urls, missing_pdfs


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
    engine: AsyncEngine,
    settings: Settings,
    master_university_id: str,
    url_ids: list[int] | None = None,
    pdf_ids: list[str] | None = None,
    task_id: str | None = None,
    skip_delta_check: bool = False,
) -> ScrapeReport:
    """Scrape the university's sources and stage the results.

    skip_delta_check=True skips the university-metadata delta check entirely
    (no LLM call, nothing staged into university_metadata_staging). Used by
    the intake-based course flow (docs/adr-intake-based-courses.md): a single
    intake's PDF carries COURSE-level numbers (that intake's fee, its English
    requirement) which must never be proposed as UNIVERSITY-level minimums.

    url_ids/pdf_ids select specific sources (per-item re-scrape): only
    those are fetched, and only their previous staging chunks are superseded.
    Both None = full scrape (every active source, whole-batch supersede).

    task_id is optional (tests call this with engine=None and no task_id,
    unaffected by the progress-logging below) -- when given, the real
    Celery task id, used to record this run's stage timing into
    scrape_run_log (app.services.scrape_progress) at each of this
    function's own natural stage boundaries, so an admin can see live
    (and after the fact) which stage a scrape actually spent its time in.
    Four stages total; chunk_and_tag+pinecone_upsert and delta_check run
    CONCURRENTLY (2026-10, see the comment at that call site), not strictly
    in sequence -- more than one stage can genuinely be "current" at once.
    """

    async def _begin_stage(stage: str) -> None:
        if task_id is not None:
            await scrape_progress.begin_stage(engine, task_id, stage)

    async def _end_stage(stage: str, detail: dict[str, Any] | None = None) -> None:
        if task_id is not None:
            await scrape_progress.end_stage(engine, task_id, stage, detail)

    current = await get_current_metadata(engine, master_university_id)

    selective = url_ids is not None or pdf_ids is not None
    if selective:
        urls = (
            await get_active_whitelist_urls(engine, master_university_id, url_ids)
            if url_ids
            else []
        )
        pdf_sources = (
            await get_pdf_sources_for_scrape(engine, master_university_id, pdf_ids)
            if pdf_ids
            else []
        )
    else:
        urls = await get_active_whitelist_urls(engine, master_university_id)
        pdf_sources = await get_pdf_sources_for_scrape(engine, master_university_id)
    if not urls and not pdf_sources:
        return ScrapeReport(
            master_university_id=master_university_id,
            pages_scraped=0,
            chunks_created=0,
            chunk_ids=[],
            pinecone_upserted=False,
            delta_fields=[],
            staged_delta_ids=[],
        )

    # each page fetches independently: a page that fails after retries is
    # marked retry-needed on its whitelist row and never blocks the others
    await _begin_stage("fetch_pages")
    fetch_results = await asyncio.gather(
        *(fetch_page_markdown(settings, url) for url in urls), return_exceptions=True
    )
    pages: list[tuple[str, str]] = []
    failed_pages: dict[str, str] = {}
    for url, result in zip(urls, fetch_results, strict=True):
        if isinstance(result, ScrapeNotConfiguredError):
            raise result  # missing API key is a task-level problem, not a page failure
        if isinstance(result, BaseException):
            failed_pages[url] = str(result)
        else:
            pages.append((url, result))

    await record_page_outcomes(
        engine, master_university_id, [url for url, _ in pages], failed_pages
    )
    await _end_stage(
        "fetch_pages",
        {
            "urls_attempted": len(urls),
            "pages_scraped": len(pages),
            "pages_failed": len(failed_pages),
        },
    )

    page_sources = [
        ChunkSource(
            source_type="url",
            content=markdown,
            data_type=suggest_data_type(url),
            source_url=url,
        )
        for url, markdown in pages
    ]
    sources = page_sources + pdf_sources
    if not sources:
        return ScrapeReport(
            master_university_id=master_university_id,
            pages_scraped=0,
            pages_failed=len(failed_pages),
            failed_urls=sorted(failed_pages),
            chunks_created=0,
            chunk_ids=[],
            pinecone_upserted=False,
            delta_fields=[],
            staged_delta_ids=[],
        )

    # created once, reused for both per-chunk program tagging (below) and the
    # metadata delta check (further down) -- both are the same provider/model
    # per settings.llm_provider, no reason to construct two separate clients
    llm = get_structured_llm(settings)

    # chunk_and_tag (+ the pinecone_upsert that depends on its chunks) and
    # delta_check run CONCURRENTLY, not sequentially -- delta_check depends
    # on neither chunks nor the Pinecone upsert, only on `sources`/`current`
    # (both already available here), so there is no real reason to make it
    # wait behind the other two. Real production incident (2026-10): the
    # scrape-activity page (app.services.scrape_progress) showed delta_check
    # as the slowest or near-slowest stage on real runs purely because it
    # was forced to queue for the shared Gemini rate limiter
    # (llm_rate_limiter.py's _gemini_rate_limiter) only AFTER chunk tagging's
    # own calls had already finished, instead of racing for a slot the
    # moment it's actually ready to run -- the limiter itself is an
    # asyncio.Lock-guarded sliding window already designed to pace
    # concurrent callers safely (see its own docstring), so this is a pure
    # wall-clock win with no quota-safety change.
    await _begin_stage("chunk_and_tag")
    if not skip_delta_check:
        await _begin_stage("delta_check")

    async def _chunk_tag_and_upsert() -> tuple[list[StagedChunk], int, bool, str | None]:
        chunks, chunks_superseded = await insert_staging_chunks(
            engine, llm, master_university_id, sources, replace_whole_batch=not selective
        )
        await _end_stage(
            "chunk_and_tag",
            {"chunks_created": len(chunks), "chunks_superseded": chunks_superseded},
        )

        await _begin_stage("pinecone_upsert")
        pinecone_upserted = True
        pinecone_error: str | None = None
        try:
            await upsert_chunk_embeddings(settings, master_university_id, chunks)
        except Exception as exc:  # a Pinecone failure must not lose the staged chunks
            pinecone_upserted = False
            pinecone_error = str(exc)[:500]
            logger.exception(
                "Pinecone embed/upsert failed for %s (%d chunks orphaned)",
                master_university_id,
                len(chunks),
            )
            await mark_chunks_orphaned(engine, [chunk.chunk_id for chunk in chunks])
        await _end_stage(
            "pinecone_upsert",
            {
                "chunk_count": len(chunks),
                "pinecone_upserted": pinecone_upserted,
                "error": pinecone_error,
            },
        )
        return chunks, chunks_superseded, pinecone_upserted, pinecone_error

    async def _run_delta_check() -> tuple[dict[str, dict[str, Any]], list[int], str | None]:
        if skip_delta_check:
            return {}, [], None
        # same URL-noise strip as chunking: more real content fits under the
        # LLM char cap; selected PDF sections feed the delta check alongside
        # the scraped pages
        combined_content = "\n\n".join(strip_link_targets(source.content) for source in sources)
        delta: dict[str, dict[str, Any]] = {}
        delta_check_error: str | None = None
        try:
            extracted = await metadata_delta.extract_metadata(llm, current, combined_content)
        except LLMRateLimitError as exc:
            # retries are exhausted — keep the staged chunks, record the failure
            # where an admin can see it, and let the task finish
            delta_check_error = str(exc)
            staged_delta_ids = await metadata_delta.store_staged_delta(
                engine, master_university_id, {}, llm.model, error=delta_check_error
            )
        else:
            delta = metadata_delta.compute_metadata_delta(current, extracted)
            staged_delta_ids = (
                await metadata_delta.store_staged_delta(
                    engine, master_university_id, delta, llm.model
                )
                if delta
                else []
            )
            # clear cases (true / non-zero numbers) are applied now; the rest wait for a person
            staged_delta_ids = await metadata_delta.auto_resolve(
                engine, master_university_id, delta, staged_delta_ids
            )
        await _end_stage(
            "delta_check",
            {"delta_fields": sorted(delta), "delta_check_error": delta_check_error},
        )
        return delta, staged_delta_ids, delta_check_error

    (chunks, chunks_superseded, pinecone_upserted, pinecone_error), (
        delta,
        staged_delta_ids,
        delta_check_error,
    ) = await asyncio.gather(_chunk_tag_and_upsert(), _run_delta_check())

    return ScrapeReport(
        master_university_id=master_university_id,
        pages_scraped=len(pages),
        pages_failed=len(failed_pages),
        failed_urls=sorted(failed_pages),
        pdfs_chunked=len(pdf_sources),
        chunks_superseded=chunks_superseded,
        chunks_created=len(chunks),
        chunk_ids=[chunk.chunk_id for chunk in chunks],
        pinecone_upserted=pinecone_upserted,
        pinecone_error=pinecone_error,
        delta_fields=sorted(delta),
        staged_delta_ids=staged_delta_ids,
        delta_check_error=delta_check_error,
    )
