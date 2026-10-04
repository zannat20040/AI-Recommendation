"""Read model for the admin UI's per-university detail page.

Pure reads — no writes, no Pinecone calls. Shares its chunk-count columns
with overview.py's list view (ChunkCounts/_chunk_counts/_CHUNK_COUNTS_SELECT,
imported from there) since both count the same status vocabulary
(staging | scraped | flagged), just scoped to one university instead of
grouped by university. proposed_changes JSONB-or-string parsing
(_parse_change) is shared with metadata_delta.py, the module that owns the
university_metadata_staging semantics this reads.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import universities
from app.services.metadata_delta import _parse_change
from app.services.overview import _CHUNK_COUNTS_SELECT, ChunkCounts, _chunk_counts


class PendingDeltaField(BaseModel):
    """One field-row still awaiting an explicit keep/accept/edit decision --
    either a real conflict (a live value the proposal disagrees with) or,
    rarely, a first-time proposal that a race left unapplied. See
    cutover._apply_staged_delta for what auto-applies at cutover vs. what
    lands here."""

    id: int
    field_name: str
    current: Any
    proposed: Any
    model_used: str | None
    created_at: datetime


class WhitelistUrlRow(BaseModel):
    id: int
    url: str
    status: str
    last_scrape_error: str | None
    added_at: datetime


class PdfRow(BaseModel):
    pdf_id: str
    original_filename: str
    status: str
    uploaded_at: datetime
    # True once at least one non-flagged (staging/scraped) chunk exists for
    # this pdf_id -- i.e. it's already been through a scrape, live or
    # awaiting cutover. Drives the admin UI's "already scraped" indicator.
    already_scraped: bool
    # Count of this pdf_id's chunks in the CURRENT (non-superseded) staging
    # batch with no Pinecone vector -- lets staff find which specific PDF is
    # the one blocking Publish's "N staging chunks orphaned" check, instead
    # of guessing across every uploaded PDF.
    orphaned_staging_count: int


class RetryableChunkRow(BaseModel):
    """One orphaned chunk eligible for a sync retry -- exactly
    app.services.retry_sync.retry_chunk_sync's eligibility scope: live
    (status='scraped'), or staging and not yet superseded (2026-10: this is
    the exact condition that blocks cutover's own completeness check for
    the WHOLE batch, and that Purge deliberately never touches -- see
    retry_sync.py's own docstring for why re-scraping the whole university
    just to fix one bad embed is the thing this specifically avoids).
    preview is a short excerpt so the admin can tell which real content
    this is without opening anything else; the actual retry POSTs chunk_id
    alone."""

    chunk_id: int
    data_type: str | None
    preview: str


class UniversityDetail(BaseModel):
    metadata: universities.UniversityRead
    whitelist: list[WhitelistUrlRow]
    pdfs: list[PdfRow]
    chunks: ChunkCounts
    retryable_chunks: list[RetryableChunkRow] = []
    pending_delta_fields: list[PendingDeltaField] = []
    # non-None = the MOST RECENT delta-check attempt for this university failed
    # before extracting anything; clears itself once a later attempt succeeds
    # (that attempt's field rows become the newest thing, not this marker)
    latest_delta_check_error: str | None = None
    # Detail-page only (not on UniversitySummary/the list view) -- drives the
    # admin "Remove Excel data" button's visibility (app/services/
    # excel_removal.py): shown only when metadata.data_source == 'excel_import'
    # AND this is > 0. Zero once that action has run (or if none ever existed).
    excel_chunks_live: int = 0


_CHUNK_COUNTS_FOR_ONE = text(f"""
    SELECT {_CHUNK_COUNTS_SELECT}
    FROM university_chunks
    WHERE master_university_id = :master_university_id
    """)

_COUNT_LIVE_EXCEL_CHUNKS = text("""
    SELECT COUNT(*) FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND source_type = 'excel' AND status = 'scraped'
    """)

_SELECT_METADATA_ROW = text("""
    SELECT * FROM university_metadata WHERE master_university_id = :master_university_id
    """)

_SELECT_WHITELIST_ROWS = text("""
    SELECT id, url, status, last_scrape_error, added_at
    FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id
    ORDER BY id
    """)

_SELECT_PDF_ROWS = text("""
    SELECT
        p.pdf_id, p.original_filename, p.status, p.uploaded_at,
        EXISTS (
            SELECT 1 FROM university_chunks c
            WHERE c.pdf_id = p.pdf_id AND c.status IN ('staging', 'scraped')
        ) AS already_scraped,
        (
            SELECT COUNT(*) FROM university_chunks c
            WHERE c.pdf_id = p.pdf_id AND c.status = 'staging'
              AND c.superseded_at IS NULL AND c.pinecone_status = 'orphaned'
        ) AS orphaned_staging_count
    FROM university_pdf_sources p
    WHERE p.master_university_id = :master_university_id
    ORDER BY p.uploaded_at DESC
    """)

_SELECT_RETRYABLE_CHUNKS = text("""
    SELECT chunk_id, data_type, LEFT(raw_chunked_data, 160) AS preview
    FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND pinecone_status = 'orphaned'
      AND (status = 'scraped' OR (status = 'staging' AND superseded_at IS NULL))
    ORDER BY chunk_id
    """)

_SELECT_PENDING_DELTA_FIELDS = text("""
    SELECT id, field_name, proposed_changes, model_used, created_at
    FROM university_metadata_staging
    WHERE master_university_id = :master_university_id
      AND field_name IS NOT NULL AND applied_at IS NULL AND superseded_at IS NULL
    ORDER BY id
    """)

_SELECT_LATEST_STAGING_ROW = text("""
    SELECT error
    FROM university_metadata_staging
    WHERE master_university_id = :master_university_id
    ORDER BY id DESC
    LIMIT 1
    """)


def _metadata_read(row: Any) -> universities.UniversityRead:
    return universities.UniversityRead(**dict(row._mapping))


async def get_university_detail(engine: AsyncEngine, master_university_id: str) -> UniversityDetail:
    params = {"master_university_id": master_university_id}
    async with engine.connect() as conn:
        metadata_row = (await conn.execute(_SELECT_METADATA_ROW, params)).first()
        if metadata_row is None:
            raise universities.UniversityNotFoundError(master_university_id)
        whitelist_rows = (await conn.execute(_SELECT_WHITELIST_ROWS, params)).all()
        pdf_rows = (await conn.execute(_SELECT_PDF_ROWS, params)).all()
        chunk_row = (await conn.execute(_CHUNK_COUNTS_FOR_ONE, params)).first()
        retryable_rows = (await conn.execute(_SELECT_RETRYABLE_CHUNKS, params)).all()
        excel_chunks_live = (await conn.execute(_COUNT_LIVE_EXCEL_CHUNKS, params)).scalar_one()
        pending_rows = (await conn.execute(_SELECT_PENDING_DELTA_FIELDS, params)).mappings().all()
        latest_row = (await conn.execute(_SELECT_LATEST_STAGING_ROW, params)).mappings().first()

    pending_delta_fields = []
    for row in pending_rows:
        change = _parse_change(row["proposed_changes"])
        pending_delta_fields.append(
            PendingDeltaField(
                id=row["id"],
                field_name=row["field_name"],
                current=change.get("current"),
                proposed=change.get("proposed"),
                model_used=row["model_used"],
                created_at=row["created_at"],
            )
        )
    latest_delta_check_error = latest_row["error"] if latest_row is not None else None

    return UniversityDetail(
        metadata=_metadata_read(metadata_row),
        whitelist=[
            WhitelistUrlRow(
                id=row.id,
                url=row.url,
                status=row.status,
                last_scrape_error=row.last_scrape_error,
                added_at=row.added_at,
            )
            for row in whitelist_rows
        ],
        pdfs=[
            PdfRow(
                pdf_id=row.pdf_id,
                original_filename=row.original_filename,
                status=row.status,
                uploaded_at=row.uploaded_at,
                already_scraped=row.already_scraped,
                orphaned_staging_count=row.orphaned_staging_count,
            )
            for row in pdf_rows
        ],
        chunks=_chunk_counts(chunk_row) if chunk_row else ChunkCounts(),
        retryable_chunks=[
            RetryableChunkRow(chunk_id=row.chunk_id, data_type=row.data_type, preview=row.preview)
            for row in retryable_rows
        ],
        pending_delta_fields=pending_delta_fields,
        latest_delta_check_error=latest_delta_check_error,
        excel_chunks_live=excel_chunks_live,
    )
