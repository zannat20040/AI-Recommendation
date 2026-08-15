"""Retry Pinecone Sync: a small, additive admin action for the two confirmed
stuck-sync states that have no other remedy path -- a live university chunk
whose vector failed to embed, and an alumni profile whose story-embedding
upsert failed. Reuses the existing embed+upsert functions for a single
row in isolation; never touches scrape/cutover/purge/delete.

Deliberately excludes:
  - staging/flagged chunks -- those already have a working remedy (re-scrape,
    or Purge for retired content), see docs/roadmap.md's own investigation.
  - approved_recommendations -- pinecone_status='orphaned' there has TWO
    meanings (failed embed, OR deliberately disavowed because the source
    recommendation was later flagged -- app.services.approved_corpus's
    orphan_approved_recommendations_for_ai_response). A generic retry would
    silently un-disavow the second case, so this tier is left out entirely
    rather than guessed at.
  - an alumni row mid-deletion (delete_initiated_at IS NOT NULL) -- see
    admin_actions.py's own docstring; retrying that row would resurrect a
    profile a right-to-erasure delete was in the middle of removing.
"""

import asyncio

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import cutover
from app.services.alumni_story import _upsert_story_embedding_sync
from app.services.scraping import StagedChunk, upsert_chunk_embeddings


class ChunkNotFoundError(Exception):
    def __init__(self, chunk_id: int) -> None:
        super().__init__(f"chunk {chunk_id} does not exist")


class ChunkNotRetryableError(Exception):
    def __init__(self, chunk_id: int, status: str, pinecone_status: str) -> None:
        super().__init__(
            f"chunk {chunk_id} is status={status!r}/pinecone_status={pinecone_status!r} — "
            "only a live (status='scraped') chunk with pinecone_status='orphaned' "
            "can be retried; staging/flagged chunks already have a working remedy "
            "(re-scrape, or Purge for retired content)"
        )


class AlumniProfileNotFoundError(Exception):
    def __init__(self, alumni_id: str) -> None:
        super().__init__(f"alumni profile {alumni_id!r} does not exist")


class AlumniNotRetryableError(Exception):
    def __init__(self, alumni_id: str) -> None:
        super().__init__(
            f"alumni profile {alumni_id!r} is not eligible for a sync retry — either "
            "its pinecone_status is not 'orphaned', or it is currently mid-deletion "
            "(delete_initiated_at is set): retrying would resurrect a profile a "
            "right-to-erasure delete is in the middle of removing"
        )


class ChunkRetrySyncReport(BaseModel):
    chunk_id: int
    success: bool
    error: str | None = None


class AlumniRetrySyncReport(BaseModel):
    alumni_id: str
    success: bool
    error: str | None = None


_SELECT_CHUNK_FOR_RETRY = text("""
    SELECT chunk_id, master_university_id, status, pinecone_status, source_type,
           source_url, pdf_id, data_type, raw_chunked_data,
           COALESCE(detected_program_tags, '{}') AS detected_program_tags
    FROM university_chunks WHERE chunk_id = :chunk_id
    """)

_MARK_CHUNK_SYNCED = text("""
    UPDATE university_chunks SET pinecone_status = 'synced' WHERE chunk_id = :chunk_id
    """)

_SELECT_ALUMNI_FOR_RETRY = text("""
    SELECT alumni_id, pinecone_status, delete_initiated_at, raw_success_story_text
    FROM alumni_profiles WHERE alumni_id = :alumni_id
    """)

_MARK_ALUMNI_SYNCED_RETRY = text("""
    UPDATE alumni_profiles SET pinecone_status = 'synced' WHERE alumni_id = :alumni_id
    """)


async def retry_chunk_sync(
    engine: AsyncEngine, settings: Settings, chunk_id: int
) -> ChunkRetrySyncReport:
    """Re-embed and re-upsert a single live, orphaned chunk's already-stored
    raw_chunked_data -- no re-scrape, no re-chunking. Writes ONLY
    pinecone_status on this one row on success; on failure, leaves it
    'orphaned' and returns the real error rather than swallowing it."""
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_CHUNK_FOR_RETRY, {"chunk_id": chunk_id})).mappings().first()
    if row is None:
        raise ChunkNotFoundError(chunk_id)
    if row["status"] != "scraped" or row["pinecone_status"] != "orphaned":
        raise ChunkNotRetryableError(chunk_id, row["status"], row["pinecone_status"])

    chunk = StagedChunk(
        chunk_id=row["chunk_id"],
        source_type=row["source_type"],
        source_url=row["source_url"],
        pdf_id=row["pdf_id"],
        data_type=row["data_type"],
        raw_chunked_data=row["raw_chunked_data"],
        detected_program_tags=list(row["detected_program_tags"]),
    )
    try:
        await upsert_chunk_embeddings(settings, row["master_university_id"], [chunk])
        # upsert_chunk_embeddings' own _vector_metadata() always writes
        # "status": "staging" (correct at real scrape-insert time, when
        # cutover hasn't promoted it yet) -- this chunk is already live
        # (status='scraped', the precondition checked above), so patch the
        # metadata to match, the same confirmed public seam cutover.py's own
        # flip uses, or this retry would be the first thing in the codebase
        # to leave Pinecone metadata genuinely stale (Postgres <-> Pinecone
        # drift, confirmed absent everywhere else this session).
        await asyncio.to_thread(
            cutover.apply_vector_statuses_sync, settings, {chunk_id: "scraped"}, True
        )
    except Exception as exc:
        return ChunkRetrySyncReport(chunk_id=chunk_id, success=False, error=str(exc))

    async with engine.begin() as conn:
        await conn.execute(_MARK_CHUNK_SYNCED, {"chunk_id": chunk_id})
    return ChunkRetrySyncReport(chunk_id=chunk_id, success=True)


async def retry_alumni_sync(
    engine: AsyncEngine, settings: Settings, alumni_id: str
) -> AlumniRetrySyncReport:
    """Re-embed and re-upsert a single orphaned alumni profile's already-
    stored raw_success_story_text. Rejects any row where delete_initiated_at
    is set (mid-deletion, see admin_actions.py's _MARK_ALUMNI_PROFILE_ORPHANED)
    -- that guard is the whole point of this function existing separately
    from a blind "retry every orphaned row" loop. Writes ONLY pinecone_status
    on success; on failure, leaves it 'orphaned' and returns the real error."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(_SELECT_ALUMNI_FOR_RETRY, {"alumni_id": alumni_id})
        ).mappings().first()
    if row is None:
        raise AlumniProfileNotFoundError(alumni_id)
    if row["pinecone_status"] != "orphaned" or row["delete_initiated_at"] is not None:
        raise AlumniNotRetryableError(alumni_id)

    try:
        await asyncio.to_thread(
            _upsert_story_embedding_sync, settings, alumni_id, row["raw_success_story_text"]
        )
    except Exception as exc:
        return AlumniRetrySyncReport(alumni_id=alumni_id, success=False, error=str(exc))

    async with engine.begin() as conn:
        await conn.execute(_MARK_ALUMNI_SYNCED_RETRY, {"alumni_id": alumni_id})
    return AlumniRetrySyncReport(alumni_id=alumni_id, success=True)
