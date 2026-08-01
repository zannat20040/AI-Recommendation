"""Remove Excel data: a manual, admin-triggered action that flags a
university's excel-imported chunks and switches its data_source back to
'scraped' -- deliberately NOT wired into cutover.py.

Real state (2026-08-02 design decision, replacing an earlier auto-flag-on-
cutover plan): excel-imported universities are allowed to coexist with real
scraped content indefinitely. cutover.py's own retire logic
(_SELECT_FLIP_SETS_FOR_UPDATE) only ever matches `source_type = 'url'` or
`source_type = 'pdf'` live chunks against a fresh staging batch -- a
`source_type = 'excel'` chunk is structurally invisible to that query no
matter what gets scraped and cut over, so cutover.py needs ZERO changes for
excel content to already survive real scrapes untouched. This module is a
completely separate, manually-triggered write path, not a hook into that
flow.

Same flag-cascade shape as whitelist.py's flag_url_removed (flag live
chunks in Postgres AND Pinecone, confirmed, before commit) -- reuses
cutover.apply_vector_statuses_sync, the same public seam that action
already uses, rather than duplicating the Pinecone-flip-with-confirm logic
a third time. Purge (admin_actions.py) already hard-deletes any 'flagged'
chunk regardless of source_type, so no new cleanup logic is needed here --
flagging is the whole job.
"""

import asyncio

from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import cutover, search_cache, universities


class RemoveExcelCascadeError(Exception):
    """The excel-chunk flag cascade could not be confirmed in Pinecone.

    The whole action rolled back (chunks untouched in Postgres,
    data_source untouched) and the Pinecone flip was reverted best-effort --
    retrying is safe.
    """


class RemoveExcelDataReport(BaseModel):
    master_university_id: str
    chunks_flagged: int = 0
    data_source: str  # the resulting value -- always 'scraped' on success


_SELECT_LIVE_EXCEL_CHUNKS_FOR_UPDATE = text("""
    SELECT chunk_id FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND source_type = 'excel' AND status = 'scraped'
    ORDER BY chunk_id
    FOR UPDATE
    """)

_FLAG_CHUNKS = text("""
    UPDATE university_chunks SET status = 'flagged'
    WHERE chunk_id = ANY(:chunk_ids)
    """)

# Only ever flips excel_import -> scraped; a university whose data_source is
# already 'scraped' (e.g. this action already ran once) is a harmless no-op
# match here, not an error -- same idempotent-safe posture as the chunk flag
# below (re-flagging an already-flagged chunk is also a no-op).
_UPDATE_DATA_SOURCE = text("""
    UPDATE university_metadata SET data_source = 'scraped', last_updated = CURRENT_TIMESTAMP
    WHERE master_university_id = :master_university_id AND data_source = 'excel_import'
    """)


async def remove_excel_data(
    engine: AsyncEngine, settings: Settings, redis: Redis, master_university_id: str
) -> RemoveExcelDataReport:
    """Flag every live (status='scraped') source_type='excel' chunk for this
    university, in Postgres AND Pinecone (confirmed) before commit, then flip
    university_metadata.data_source from 'excel_import' to 'scraped' in the
    SAME transaction. A university with zero live excel chunks (e.g. this
    action already ran) is a harmless no-op: chunks_flagged=0, data_source
    still reported as whatever it now is.

    A Pinecone failure reverts the vector flip and rolls the whole action
    back -- nothing is left half-flagged."""
    if not await universities.university_exists(engine, master_university_id):
        raise universities.UniversityNotFoundError(master_university_id)

    async with engine.begin() as conn:
        live_ids = list(
            (
                await conn.execute(
                    _SELECT_LIVE_EXCEL_CHUNKS_FOR_UPDATE,
                    {"master_university_id": master_university_id},
                )
            ).scalars()
        )
        if live_ids:
            await conn.execute(_FLAG_CHUNKS, {"chunk_ids": live_ids})
            statuses = {chunk_id: "flagged" for chunk_id in live_ids}
            try:
                await asyncio.to_thread(
                    cutover.apply_vector_statuses_sync, settings, statuses, True
                )
            except Exception as exc:
                # best-effort revert, then propagate: the transaction rolls
                # back so Postgres never disagrees with Pinecone
                revert = {chunk_id: "scraped" for chunk_id in live_ids}
                try:
                    await asyncio.to_thread(
                        cutover.apply_vector_statuses_sync, settings, revert, True
                    )
                    detail = "the Pinecone flip was reverted"
                except Exception as revert_exc:
                    detail = (
                        f"AND the Pinecone revert failed ({revert_exc}) — the next "
                        "cutover's consistency scan will heal the drift"
                    )
                raise RemoveExcelCascadeError(
                    f"flagging excel chunks in Pinecone failed ({exc}); the action "
                    f"was rolled back and {detail} — retrying Remove Excel data is safe"
                ) from exc
        await conn.execute(_UPDATE_DATA_SOURCE, {"master_university_id": master_university_id})
        # commit here — Pinecone confirmed first
    if live_ids:
        # only when live content actually changed -- matches whitelist.py's
        # flag_url_removed's own reasoning
        await search_cache.invalidate_university(redis, master_university_id)
    return RemoveExcelDataReport(
        master_university_id=master_university_id,
        chunks_flagged=len(live_ids),
        data_source="scraped",
    )
