"""Read models for the admin UI: universities list + per-university detail.

Pure reads — no writes, no Pinecone calls. Chunk counts follow the status
vocabulary (staging | scraped | flagged) plus the two bookkeeping views the
admin needs: superseded (retired staging awaiting Purge) and orphaned
(rows whose Pinecone vector is missing).
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import universities


class ChunkCounts(BaseModel):
    staging: int = 0  # pending promotion (not superseded)
    scraped: int = 0  # live
    flagged: int = 0  # retired, awaiting Purge
    superseded: int = 0  # staging that will never go live, awaiting Purge
    orphaned: int = 0  # rows with no Pinecone vector
    purge_failed: int = 0  # stamped purge_failed_at — a Purge's Pinecone delete
    # failed and needs a retry; never silent, always visible on the university


class StagedDeltaInfo(BaseModel):
    id: int
    proposed_changes: dict[str, Any]
    model_used: str | None
    error: str | None
    applied_at: datetime | None
    created_at: datetime


class UniversitySummary(BaseModel):
    master_university_id: str
    university_name: str
    country: str | None = None
    last_updated: datetime
    active_urls: int = 0
    removed_urls: int = 0
    urls_with_errors: int = 0
    active_pdfs: int = 0
    chunks: ChunkCounts = ChunkCounts()
    has_unapplied_delta: bool = False
    delta_check_failed: bool = False


class WhitelistUrlRow(BaseModel):
    id: int
    url: str
    status: str
    last_scrape_error: str | None
    added_at: datetime


class PdfSectionRow(BaseModel):
    id: int
    section_index: int
    heading: str | None
    data_type: str | None
    status: str


class PdfRow(BaseModel):
    pdf_id: str
    original_filename: str
    status: str
    uploaded_at: datetime
    sections: list[PdfSectionRow] = []


class UniversityDetail(BaseModel):
    metadata: universities.UniversityRead
    whitelist: list[WhitelistUrlRow]
    pdfs: list[PdfRow]
    chunks: ChunkCounts
    newest_delta: StagedDeltaInfo | None


_SELECT_ALL_UNIVERSITIES = text("""
    SELECT master_university_id, university_name, country, last_updated
    FROM university_metadata
    ORDER BY university_name
    """)

_URL_COUNTS_BY_UNIVERSITY = text("""
    SELECT master_university_id,
           COUNT(*) FILTER (WHERE status = 'active') AS active_urls,
           COUNT(*) FILTER (WHERE status = 'removed') AS removed_urls,
           COUNT(*) FILTER (WHERE status = 'active' AND last_scrape_error IS NOT NULL)
               AS urls_with_errors
    FROM university_whitelist_urls
    GROUP BY master_university_id
    """)

_PDF_COUNTS_BY_UNIVERSITY = text("""
    SELECT master_university_id,
           COUNT(*) FILTER (WHERE status = 'active') AS active_pdfs
    FROM university_pdf_sources
    GROUP BY master_university_id
    """)

_CHUNK_COUNTS_SELECT = """
    COUNT(*) FILTER (WHERE status = 'staging' AND superseded_at IS NULL) AS staging,
    COUNT(*) FILTER (WHERE status = 'scraped') AS scraped,
    COUNT(*) FILTER (WHERE status = 'flagged') AS flagged,
    COUNT(*) FILTER (WHERE status = 'staging' AND superseded_at IS NOT NULL) AS superseded,
    COUNT(*) FILTER (WHERE pinecone_status = 'orphaned') AS orphaned,
    COUNT(*) FILTER (WHERE purge_failed_at IS NOT NULL) AS purge_failed
    """

_CHUNK_COUNTS_BY_UNIVERSITY = text(f"""
    SELECT master_university_id, {_CHUNK_COUNTS_SELECT}
    FROM university_chunks
    GROUP BY master_university_id
    """)

_CHUNK_COUNTS_FOR_ONE = text(f"""
    SELECT {_CHUNK_COUNTS_SELECT}
    FROM university_chunks
    WHERE master_university_id = :master_university_id
    """)

_NEWEST_DELTA_BY_UNIVERSITY = text("""
    SELECT DISTINCT ON (master_university_id)
           master_university_id, error, applied_at
    FROM university_metadata_staging
    ORDER BY master_university_id, id DESC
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
    SELECT pdf_id, original_filename, status, uploaded_at
    FROM university_pdf_sources
    WHERE master_university_id = :master_university_id
    ORDER BY uploaded_at, pdf_id
    """)

_SELECT_SECTION_ROWS = text("""
    SELECT id, pdf_id, section_index, heading, data_type, status
    FROM university_pdf_sections
    WHERE master_university_id = :master_university_id
    ORDER BY pdf_id, section_index
    """)

_SELECT_NEWEST_DELTA_FULL = text("""
    SELECT id, proposed_changes, model_used, error, applied_at, created_at
    FROM university_metadata_staging
    WHERE master_university_id = :master_university_id
    ORDER BY id DESC
    LIMIT 1
    """)


def _chunk_counts(row: Any) -> ChunkCounts:
    return ChunkCounts(
        staging=row.staging,
        scraped=row.scraped,
        flagged=row.flagged,
        superseded=row.superseded,
        orphaned=row.orphaned,
        purge_failed=row.purge_failed,
    )


async def list_universities(engine: AsyncEngine) -> list[UniversitySummary]:
    async with engine.connect() as conn:
        universities_rows = (await conn.execute(_SELECT_ALL_UNIVERSITIES)).all()
        url_counts = {
            row.master_university_id: row
            for row in (await conn.execute(_URL_COUNTS_BY_UNIVERSITY)).all()
        }
        pdf_counts = {
            row.master_university_id: row
            for row in (await conn.execute(_PDF_COUNTS_BY_UNIVERSITY)).all()
        }
        chunk_counts = {
            row.master_university_id: row
            for row in (await conn.execute(_CHUNK_COUNTS_BY_UNIVERSITY)).all()
        }
        deltas = {
            row.master_university_id: row
            for row in (await conn.execute(_NEWEST_DELTA_BY_UNIVERSITY)).all()
        }

    summaries = []
    for row in universities_rows:
        university_id = row.master_university_id
        urls = url_counts.get(university_id)
        pdfs = pdf_counts.get(university_id)
        chunks = chunk_counts.get(university_id)
        delta = deltas.get(university_id)
        summaries.append(
            UniversitySummary(
                master_university_id=university_id,
                university_name=row.university_name,
                country=row.country,
                last_updated=row.last_updated,
                active_urls=urls.active_urls if urls else 0,
                removed_urls=urls.removed_urls if urls else 0,
                urls_with_errors=urls.urls_with_errors if urls else 0,
                active_pdfs=pdfs.active_pdfs if pdfs else 0,
                chunks=_chunk_counts(chunks) if chunks else ChunkCounts(),
                has_unapplied_delta=delta is not None
                and delta.applied_at is None
                and delta.error is None,
                delta_check_failed=delta is not None
                and delta.applied_at is None
                and delta.error is not None,
            )
        )
    return summaries


def _metadata_read(row: Any) -> universities.UniversityRead:
    data = dict(row._mapping)
    data["available_intakes"] = data.get("available_intakes") or []
    data["available_degrees"] = data.get("available_degrees") or []
    return universities.UniversityRead(**data)


async def get_university_detail(engine: AsyncEngine, master_university_id: str) -> UniversityDetail:
    params = {"master_university_id": master_university_id}
    async with engine.connect() as conn:
        metadata_row = (await conn.execute(_SELECT_METADATA_ROW, params)).first()
        if metadata_row is None:
            raise universities.UniversityNotFoundError(master_university_id)
        whitelist_rows = (await conn.execute(_SELECT_WHITELIST_ROWS, params)).all()
        pdf_rows = (await conn.execute(_SELECT_PDF_ROWS, params)).all()
        section_rows = (await conn.execute(_SELECT_SECTION_ROWS, params)).all()
        chunk_row = (await conn.execute(_CHUNK_COUNTS_FOR_ONE, params)).first()
        delta_row = (await conn.execute(_SELECT_NEWEST_DELTA_FULL, params)).mappings().first()

    sections_by_pdf: dict[str, list[PdfSectionRow]] = {}
    for row in section_rows:
        sections_by_pdf.setdefault(row.pdf_id, []).append(
            PdfSectionRow(
                id=row.id,
                section_index=row.section_index,
                heading=row.heading,
                data_type=row.data_type,
                status=row.status,
            )
        )

    newest_delta = None
    if delta_row is not None:
        proposed = delta_row["proposed_changes"]
        newest_delta = StagedDeltaInfo(
            id=delta_row["id"],
            proposed_changes=proposed if isinstance(proposed, dict) else {},
            model_used=delta_row["model_used"],
            error=delta_row["error"],
            applied_at=delta_row["applied_at"],
            created_at=delta_row["created_at"],
        )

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
                sections=sections_by_pdf.get(row.pdf_id, []),
            )
            for row in pdf_rows
        ],
        chunks=_chunk_counts(chunk_row) if chunk_row else ChunkCounts(),
        newest_delta=newest_delta,
    )
