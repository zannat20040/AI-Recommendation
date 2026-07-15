"""Cutover: promote staged chunks to live and retire the previous live set.

Status flips (CLAUDE.md vocabulary — staging | scraped | flagged only):
- current 'scraped' chunks  -> 'flagged'  (retired, purgeable later)
- current 'staging' chunks  -> 'scraped'  (the new live set)

Safety order: both UPDATEs run in ONE Postgres transaction that is held open
while the same status flip is applied to the Pinecone vector metadata and
CONFIRMED by fetching the vectors back. Postgres commits only after Pinecone
is confirmed; any failure reverts the Pinecone metadata to its pre-flip
values and rolls the transaction back, then the whole flip is retried —
CUTOVER_MAX_ATTEMPTS attempts in total. A failed cutover therefore leaves
both stores exactly as they were.

The flip runs only after a completeness check across all selected sources:
every active whitelist URL and every selected PDF section must have staging
chunks, no URL may be marked retry-needed, and no staging chunk may be
orphaned in Pinecone.

Applying the staged metadata delta (university_metadata_staging -> live row)
is a separate admin approval action, not part of this chunk cutover.
"""

import asyncio

from pinecone import Pinecone
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings

CUTOVER_MAX_ATTEMPTS = 3
CUTOVER_RETRY_WAITS_SECONDS = (2.0, 5.0)  # waits between the 3 total attempts
PINECONE_FETCH_BATCH_SIZE = 100


class CutoverNotConfiguredError(Exception):
    def __init__(self, missing: str) -> None:
        super().__init__(f"{missing} is not configured")


class PineconeFlipError(Exception):
    """The Pinecone metadata flip failed or could not be confirmed."""


class _FlipFailed(Exception):
    """Internal: the flip failed after Pinecone was touched — carries the ids to revert."""

    def __init__(self, cause: Exception, statuses: dict[int, str]) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.statuses = statuses  # chunk_id -> status that was being applied


class CompletenessIssue(BaseModel):
    # url_missing_chunks | url_scrape_error | section_missing_chunks
    # | orphaned_chunks | nothing_staged
    kind: str
    detail: str


class CutoverReport(BaseModel):
    master_university_id: str
    completeness_passed: bool
    issues: list[CompletenessIssue] = []
    promoted_chunks: int = 0  # staging -> scraped
    flagged_chunks: int = 0  # scraped -> flagged
    attempts: int = 0
    success: bool
    error: str | None = None


_SELECT_URLS_MISSING_CHUNKS = text("""
    SELECT w.url FROM university_whitelist_urls w
    WHERE w.master_university_id = :master_university_id AND w.status = 'active'
      AND NOT EXISTS (
          SELECT 1 FROM university_chunks c
          WHERE c.master_university_id = w.master_university_id
            AND c.status = 'staging' AND c.source_type = 'url' AND c.source_url = w.url
      )
    ORDER BY w.id
    """)

_SELECT_URLS_WITH_SCRAPE_ERROR = text("""
    SELECT url FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id AND status = 'active'
      AND last_scrape_error IS NOT NULL
    ORDER BY id
    """)

_SELECT_SECTIONS_MISSING_CHUNKS = text("""
    SELECT s.pdf_id, s.section_index FROM university_pdf_sections s
    JOIN university_pdf_sources p ON p.pdf_id = s.pdf_id
    WHERE s.master_university_id = :master_university_id
      AND s.status = 'active' AND p.status = 'active'
      AND NOT EXISTS (
          SELECT 1 FROM university_chunks c
          WHERE c.status = 'staging' AND c.pdf_section_id = s.id
      )
    ORDER BY s.pdf_id, s.section_index
    """)

_COUNT_ORPHANED_STAGING = text("""
    SELECT COUNT(*) FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND status = 'staging' AND pinecone_status = 'orphaned'
    """)

_COUNT_STAGING = text("""
    SELECT COUNT(*) FROM university_chunks
    WHERE master_university_id = :master_university_id AND status = 'staging'
    """)

# FOR UPDATE: hold the row locks for the whole flip so nothing can change the
# chunk sets between the UPDATEs and the commit
_SELECT_FLIP_SETS_FOR_UPDATE = text("""
    SELECT chunk_id, status FROM university_chunks
    WHERE master_university_id = :master_university_id AND status IN ('scraped', 'staging')
    ORDER BY chunk_id
    FOR UPDATE
    """)

_FLIP_SCRAPED_TO_FLAGGED = text("""
    UPDATE university_chunks SET status = 'flagged'
    WHERE chunk_id = ANY(:chunk_ids)
    """)

_FLIP_STAGING_TO_SCRAPED = text("""
    UPDATE university_chunks SET status = 'scraped'
    WHERE chunk_id = ANY(:chunk_ids)
    """)


async def check_completeness(
    engine: AsyncEngine, master_university_id: str
) -> list[CompletenessIssue]:
    """Every selected source must be fully staged before a cutover may run."""
    issues: list[CompletenessIssue] = []
    params = {"master_university_id": master_university_id}
    async with engine.connect() as conn:
        for url in (await conn.execute(_SELECT_URLS_MISSING_CHUNKS, params)).scalars():
            issues.append(
                CompletenessIssue(
                    kind="url_missing_chunks",
                    detail=f"whitelisted url {url!r} has no staging chunks",
                )
            )
        for url in (await conn.execute(_SELECT_URLS_WITH_SCRAPE_ERROR, params)).scalars():
            issues.append(
                CompletenessIssue(
                    kind="url_scrape_error",
                    detail=f"whitelisted url {url!r} failed its last scrape and needs a retry",
                )
            )
        for row in (await conn.execute(_SELECT_SECTIONS_MISSING_CHUNKS, params)).all():
            issues.append(
                CompletenessIssue(
                    kind="section_missing_chunks",
                    detail=(
                        f"selected section {row.section_index} of pdf {row.pdf_id!r} "
                        "has no staging chunks"
                    ),
                )
            )
        orphaned = (await conn.execute(_COUNT_ORPHANED_STAGING, params)).scalar_one()
        if orphaned:
            issues.append(
                CompletenessIssue(
                    kind="orphaned_chunks",
                    detail=f"{orphaned} staging chunks have no Pinecone vector (orphaned)",
                )
            )
        staged = (await conn.execute(_COUNT_STAGING, params)).scalar_one()
        if not staged:
            issues.append(
                CompletenessIssue(
                    kind="nothing_staged",
                    detail="there are no staging chunks to promote",
                )
            )
    return issues


def _set_pinecone_status_sync(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
    """Apply status metadata to vectors; with confirm, fetch back and verify each one."""
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_university_index)
    for chunk_id, status in statuses.items():
        index.update(id=str(chunk_id), set_metadata={"status": status})
    if not confirm:
        return
    vector_ids = [str(chunk_id) for chunk_id in statuses]
    for start in range(0, len(vector_ids), PINECONE_FETCH_BATCH_SIZE):
        batch = vector_ids[start : start + PINECONE_FETCH_BATCH_SIZE]
        fetched = index.fetch(ids=batch).vectors
        for vector_id in batch:
            vector = fetched.get(vector_id)
            if vector is None:
                raise PineconeFlipError(f"vector {vector_id} is missing from Pinecone")
            status = (vector.metadata or {}).get("status")
            if status != statuses[int(vector_id)]:
                raise PineconeFlipError(
                    f"vector {vector_id} status is {status!r} after the flip, "
                    f"expected {statuses[int(vector_id)]!r}"
                )


async def _flip_once(
    engine: AsyncEngine, settings: Settings, master_university_id: str
) -> tuple[int, int]:
    """One flip attempt. Postgres commits only after the Pinecone flip is confirmed."""
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                _SELECT_FLIP_SETS_FOR_UPDATE, {"master_university_id": master_university_id}
            )
        ).all()
        to_flag = [row.chunk_id for row in rows if row.status == "scraped"]
        to_promote = [row.chunk_id for row in rows if row.status == "staging"]

        if to_flag:
            await conn.execute(_FLIP_SCRAPED_TO_FLAGGED, {"chunk_ids": to_flag})
        if to_promote:
            await conn.execute(_FLIP_STAGING_TO_SCRAPED, {"chunk_ids": to_promote})

        statuses = {chunk_id: "flagged" for chunk_id in to_flag} | {
            chunk_id: "scraped" for chunk_id in to_promote
        }
        try:
            await asyncio.to_thread(_set_pinecone_status_sync, settings, statuses, True)
        except Exception as exc:
            # propagating rolls the transaction back; the caller reverts Pinecone
            raise _FlipFailed(exc, statuses) from exc
        # transaction commits here — after Pinecone confirmed
    return len(to_flag), len(to_promote)


async def _revert_pinecone(settings: Settings, statuses: dict[int, str]) -> Exception | None:
    """Best-effort revert of a failed flip: put every touched vector back."""
    reverted = {
        chunk_id: ("scraped" if status == "flagged" else "staging")
        for chunk_id, status in statuses.items()
    }
    try:
        await asyncio.to_thread(_set_pinecone_status_sync, settings, reverted, True)
    except Exception as exc:
        return exc
    return None


async def run_cutover(
    engine: AsyncEngine, settings: Settings, master_university_id: str
) -> CutoverReport:
    if not settings.pinecone_api_key:
        raise CutoverNotConfiguredError("PINECONE_API_KEY")

    issues = await check_completeness(engine, master_university_id)
    if issues:
        return CutoverReport(
            master_university_id=master_university_id,
            completeness_passed=False,
            issues=issues,
            success=False,
            error="completeness check failed — nothing was flipped",
        )

    last_error = ""
    for attempt in range(1, CUTOVER_MAX_ATTEMPTS + 1):
        try:
            flagged, promoted = await _flip_once(engine, settings, master_university_id)
        except _FlipFailed as failed:
            last_error = str(failed.cause)
            revert_error = await _revert_pinecone(settings, failed.statuses)
            if revert_error is not None:
                # both the flip and its revert failed: stop retrying and surface
                # loudly — Pinecone may disagree with Postgres until re-synced
                return CutoverReport(
                    master_university_id=master_university_id,
                    completeness_passed=True,
                    attempts=attempt,
                    success=False,
                    error=(
                        f"flip failed ({last_error}) AND the Pinecone revert failed "
                        f"({revert_error}) — Pinecone metadata needs manual reconciliation"
                    ),
                )
        except Exception as exc:  # Postgres-side failure: nothing in Pinecone to revert
            last_error = str(exc)
        else:
            return CutoverReport(
                master_university_id=master_university_id,
                completeness_passed=True,
                promoted_chunks=promoted,
                flagged_chunks=flagged,
                attempts=attempt,
                success=True,
            )
        if attempt < CUTOVER_MAX_ATTEMPTS:
            await asyncio.sleep(CUTOVER_RETRY_WAITS_SECONDS[attempt - 1])

    return CutoverReport(
        master_university_id=master_university_id,
        completeness_passed=True,
        attempts=CUTOVER_MAX_ATTEMPTS,
        success=False,
        error=f"cutover failed after {CUTOVER_MAX_ATTEMPTS} attempts: {last_error}",
    )
