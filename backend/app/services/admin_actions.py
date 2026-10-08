"""Admin actions that hard-delete: Delete Entity, Clean Up (Purge), Delete
Alumni Profile, and Delete Lead (student submission).

Non-negotiable order (CLAUDE.md / roadmap.md §9.2): Pinecone first, then
Postgres — never the reverse. A failed Pinecone delete aborts before any
Postgres row is touched. If Postgres fails AFTER vectors were deleted, the
affected chunk rows are marked pinecone_status='orphaned' (orphan tracking):
the rows survive with an honest marker, and the next Purge skips the
Pinecone step for them and just finishes the row deletion.

Delete Entity removes the whole university (metadata, whitelist, PDFs +
files, chunks, staged deltas). Purge removes only what earlier flag-style
removals retired: flagged chunks, superseded staging chunks, 'removed'
whitelist/PDF rows — and only rows no remaining chunk still references.

Delete Alumni Profile is different in kind from the two above: it is an
IMMEDIATE hard delete, never the flag-first pattern used elsewhere in this
codebase (whitelist/PDF "remove" = flag; alumni_profiles.status='flagged'
is its own separate thing and is untouched by this action). This backs a
right-to-erasure request for personal data, so there is no flag-then-purge
staging period — same Pinecone-first-then-Postgres order, same fetch-back
confirmation, but the Postgres step runs unconditionally in the very same
call, not on a later Purge. If that Postgres step fails, the row is marked
pinecone_status='orphaned' AND delete_initiated_at (this module's
_MARK_ALUMNI_PROFILE_ORPHANED, distinct from alumni.py's own
_MARK_ALUMNI_ORPHANED for a failed initial embed) -- app.services.retry_sync's
retry_alumni_sync() checks this column so it never re-syncs a profile that's
actually mid-deletion.

Delete Lead is the same immediate-hard-delete shape as Delete Alumni
Profile, admin-triggered for a student lead that's no longer wanted
(student_submissions has no flag-first state of its own either). It differs
in WHAT needs a Pinecone step first: student_submissions itself carries no
vector, but any approved_recommendations row it produced does (the 3rd
matching tier's corpus) -- those are deleted and fetch-back confirmed first,
then one Postgres transaction deletes the student_submissions row, which
cascades to every other dependent table in a single statement (see
docs/schema.sql's real ON DELETE CASCADE chain). If that Postgres step
fails, the affected approved_recommendations rows are marked
pinecone_status='orphaned' the same way a chunk row is after a failed
Delete Entity.
"""

import asyncio
import time
from typing import Any

from pinecone import Pinecone
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import search_cache, universities
from app.services.pinecone_delete import (
    PINECONE_CONFIRM_WAITS_SECONDS as PINECONE_DELETE_CONFIRM_WAITS_SECONDS,
)
from app.services.pinecone_delete import (
    PINECONE_DELETE_BATCH_SIZE,
    PineconeDeleteError,
    _still_present,
)
from app.services.student_submissions import SubmissionNotFoundError


class AdminActionNotConfiguredError(Exception):
    def __init__(self, missing: str) -> None:
        super().__init__(f"{missing} is not configured")


class UniversityHasAlumniError(Exception):
    def __init__(self, master_university_id: str, count: int) -> None:
        super().__init__(
            f"university {master_university_id!r} has {count} alumni profiles — "
            "reassign or remove them before deleting the entity"
        )
        self.count = count


class AlumniProfileNotFoundError(Exception):
    def __init__(self, alumni_id: str) -> None:
        super().__init__(f"alumni profile {alumni_id!r} does not exist")


class DeleteEntityReport(BaseModel):
    master_university_id: str
    vectors_deleted: int = 0
    chunks_deleted: int = 0
    urls_deleted: int = 0
    pdfs_deleted: int = 0
    deltas_deleted: int = 0
    files_deleted: int = 0
    orphaned_marked: int = 0  # rows marked orphaned because PG failed after Pinecone
    success: bool
    error: str | None = None


class PurgeReport(BaseModel):
    master_university_id: str
    vectors_deleted: int = 0
    chunks_deleted: int = 0
    urls_deleted: int = 0
    pdfs_deleted: int = 0
    files_deleted: int = 0
    orphaned_marked: int = 0  # rows marked orphaned because PG failed after Pinecone
    purge_failed_marked: int = 0  # rows stamped purge_failed_at because Pinecone itself failed
    success: bool
    error: str | None = None


class DeleteAlumniProfileReport(BaseModel):
    alumni_id: str
    batches_unlinked: int = 0  # alumni_batches rows that pointed here, kept but unlinked
    success: bool
    error: str | None = None


class DeleteStudentSubmissionReport(BaseModel):
    submission_id: str
    approved_corpus_vectors_deleted: int = 0
    success: bool
    error: str | None = None


_COUNT_ALUMNI = text("""
    SELECT COUNT(*) FROM alumni_profiles WHERE master_university_id = :master_university_id
    """)

_SELECT_ALL_CHUNKS = text("""
    SELECT chunk_id, pinecone_status FROM university_chunks
    WHERE master_university_id = :master_university_id
    ORDER BY chunk_id
    """)

# purge targets: retired content only — flagged chunks and superseded staging
_SELECT_PURGEABLE_CHUNKS = text("""
    SELECT chunk_id, pinecone_status FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND (status = 'flagged' OR (status = 'staging' AND superseded_at IS NOT NULL))
    ORDER BY chunk_id
    """)

_MARK_CHUNKS_ORPHANED = text("""
    UPDATE university_chunks SET pinecone_status = 'orphaned'
    WHERE chunk_id = ANY(:chunk_ids)
    """)

# durable retry marker for the OTHER failure side: the Pinecone delete call
# itself failed, so the vectors (probably) still exist. The rows stay
# purgeable, so the next Purge naturally retries them — this stamp is the
# trace that a purge was attempted and needs that retry (roadmap §9.3).
_MARK_CHUNKS_PURGE_FAILED = text("""
    UPDATE university_chunks SET purge_failed_at = CURRENT_TIMESTAMP
    WHERE chunk_id = ANY(:chunk_ids)
    """)

_DELETE_CHUNKS = text("""
    DELETE FROM university_chunks WHERE chunk_id = ANY(:chunk_ids)
    """)

_DELETE_ALL_CHUNKS = text("""
    DELETE FROM university_chunks WHERE master_university_id = :master_university_id
    """)

_DELETE_ALL_PDFS = text("""
    DELETE FROM university_pdf_sources WHERE master_university_id = :master_university_id
    """)

_DELETE_ALL_URLS = text("""
    DELETE FROM university_whitelist_urls WHERE master_university_id = :master_university_id
    """)

_DELETE_ALL_DELTAS = text("""
    DELETE FROM university_metadata_staging WHERE master_university_id = :master_university_id
    """)

_DELETE_UNIVERSITY = text("""
    DELETE FROM university_metadata WHERE master_university_id = :master_university_id
    """)

# purge deletes only 'removed' rows that no surviving chunk still references —
# a removed pdf with live chunks stays until those chunks are flagged (next
# cutover) and purged
_DELETE_REMOVED_PDFS_UNREFERENCED = text("""
    DELETE FROM university_pdf_sources p
    WHERE p.master_university_id = :master_university_id AND p.status = 'removed'
      AND NOT EXISTS (SELECT 1 FROM university_chunks c WHERE c.pdf_id = p.pdf_id)
    """)

_DELETE_REMOVED_URLS = text("""
    DELETE FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id AND status = 'removed'
    """)

_ALUMNI_PROFILE_EXISTS = text("""
    SELECT 1 FROM alumni_profiles WHERE alumni_id = :alumni_id
    """)

# alumni_batches.alumni_id REFERENCES alumni_profiles(alumni_id) with no
# ON DELETE clause -- every stored profile has at least one such batch row,
# so the profile delete below would always hit a foreign-key violation
# unless this runs first, in the SAME transaction. The batch row itself is
# kept (an already-PII-redacted historical review record) rather than
# cascaded — explicit product decision, 2026-07-17.
_UNLINK_ALUMNI_BATCHES = text("""
    UPDATE alumni_batches SET alumni_id = NULL WHERE alumni_id = :alumni_id
    """)

_DELETE_ALUMNI_PROFILE = text("""
    DELETE FROM alumni_profiles WHERE alumni_id = :alumni_id
    """)

# delete_initiated_at is the durable signal that this row's real Pinecone
# vector was already removed by this call -- a retry-sync action must never
# treat this orphaned row as "safe to re-embed" the way a failed-initial-
# embed orphan is (that path, alumni.py's _MARK_ALUMNI_ORPHANED, never sets
# this column).
_MARK_ALUMNI_PROFILE_ORPHANED = text("""
    UPDATE alumni_profiles SET pinecone_status = 'orphaned', delete_initiated_at = CURRENT_TIMESTAMP
    WHERE alumni_id = :alumni_id
    """)

_SUBMISSION_EXISTS = text("""
    SELECT 1 FROM student_submissions WHERE submission_id = :submission_id
    """)

# Every OTHER table a lead's row touches (student_submission_recommendations,
# student_submission_ai_responses, ai_response_candidate_reviews,
# student_submission_contacts, student_submission_documents, and
# approved_recommendations itself) has a real ON DELETE CASCADE straight to
# student_submissions (docs/schema.sql) -- this one DELETE removes all of
# them in a single transaction. Only approved_recommendations carries a real
# Pinecone vector, which is why that's the only thing deleted beforehand.
_SELECT_SYNCED_APPROVED_RECOMMENDATION_IDS_FOR_SUBMISSION = text("""
    SELECT id FROM approved_recommendations
    WHERE submission_id = :submission_id AND pinecone_status = 'synced'
    """)

_DELETE_STUDENT_SUBMISSION = text("""
    DELETE FROM student_submissions WHERE submission_id = :submission_id
    """)

_MARK_APPROVED_RECOMMENDATIONS_ORPHANED_FOR_SUBMISSION = text("""
    UPDATE approved_recommendations SET pinecone_status = 'orphaned'
    WHERE submission_id = :submission_id
    """)


def _delete_vectors_sync(settings: Settings, chunk_ids: list[int]) -> None:
    """Delete vectors by id, then fetch back and confirm every one is gone.

    Same confirmation pattern as the cutover flip: Postgres is only touched
    after Pinecone's state is verified, never on the delete call's say-so.

    Pinecone serverless deletes are eventually consistent — a fetch issued
    immediately after a successful delete can still return the vector for a
    few seconds (observed live on 2026-07-16). The confirmation therefore
    polls with bounded backoff and only vectors that survive every retry
    fail the delete.
    """
    index = Pinecone(api_key=settings.pinecone_api_key).Index(settings.pinecone_university_index)
    vector_ids = [str(chunk_id) for chunk_id in chunk_ids]
    for start in range(0, len(vector_ids), PINECONE_DELETE_BATCH_SIZE):
        index.delete(ids=vector_ids[start : start + PINECONE_DELETE_BATCH_SIZE])

    remaining = vector_ids
    for wait in (*PINECONE_DELETE_CONFIRM_WAITS_SECONDS, None):
        remaining = _still_present(index, remaining)
        if not remaining:
            return
        if wait is None:
            raise PineconeDeleteError(
                f"{len(remaining)} vectors still present after delete and "
                f"{len(PINECONE_DELETE_CONFIRM_WAITS_SECONDS)} confirmation retries "
                f"(e.g. {remaining[:5]}) — aborting before any Postgres delete"
            )
        time.sleep(wait)


async def _delete_synced_vectors(settings: Settings, synced_ids: list[int]) -> None:
    """Pinecone FIRST. Raises before any Postgres row is touched on failure."""
    if not synced_ids:
        return
    if not settings.pinecone_api_key:
        raise AdminActionNotConfiguredError("PINECONE_API_KEY")
    await asyncio.to_thread(_delete_vectors_sync, settings, synced_ids)


def _delete_alumni_vector_sync(settings: Settings, alumni_id: str) -> None:
    """Delete this alumni's single Pinecone vector (id == alumni_id), then
    fetch back and confirm it's gone — same confirmation pattern as
    _delete_vectors_sync (Delete Entity). Always attempted regardless of the
    row's pinecone_status: this backs a right-to-erasure request, so a
    stale/wrong status must never leave a vector behind. Deleting an id
    that was never actually synced is a harmless no-op in Pinecone."""
    index = Pinecone(api_key=settings.pinecone_api_key).Index(settings.pinecone_alumni_index)
    index.delete(ids=[alumni_id])

    remaining = [alumni_id]
    for wait in (*PINECONE_DELETE_CONFIRM_WAITS_SECONDS, None):
        remaining = _still_present(index, remaining)
        if not remaining:
            return
        if wait is None:
            raise PineconeDeleteError(
                f"vector {alumni_id!r} still present after delete and "
                f"{len(PINECONE_DELETE_CONFIRM_WAITS_SECONDS)} confirmation retries — "
                "aborting before any Postgres delete"
            )
        time.sleep(wait)


async def _delete_alumni_vector(settings: Settings, alumni_id: str) -> None:
    """Pinecone FIRST. Raises before any Postgres row is touched on failure."""
    if not settings.pinecone_api_key:
        raise AdminActionNotConfiguredError("PINECONE_API_KEY")
    await asyncio.to_thread(_delete_alumni_vector_sync, settings, alumni_id)


async def _mark_orphaned_best_effort(
    engine: AsyncEngine, chunk_ids: list[int]
) -> tuple[int, str | None]:
    """Orphan tracking after a partial failure (vectors gone, rows still there)."""
    return await _stamp_best_effort(engine, _MARK_CHUNKS_ORPHANED, chunk_ids)


async def _mark_purge_failed_best_effort(
    engine: AsyncEngine, chunk_ids: list[int]
) -> tuple[int, str | None]:
    """Durable trace after a failed Pinecone delete (vectors still there, rows too)."""
    return await _stamp_best_effort(engine, _MARK_CHUNKS_PURGE_FAILED, chunk_ids)


async def _stamp_best_effort(
    engine: AsyncEngine, statement: Any, chunk_ids: list[int]
) -> tuple[int, str | None]:
    if not chunk_ids:
        return 0, None
    try:
        async with engine.begin() as conn:
            await conn.execute(statement, {"chunk_ids": chunk_ids})
    except Exception as exc:
        return 0, str(exc)
    return len(chunk_ids), None


async def delete_university(
    engine: AsyncEngine, settings: Settings, master_university_id: str
) -> DeleteEntityReport:
    """Delete Entity: the whole university, Pinecone-first, then one PG transaction."""
    if not await universities.university_exists(engine, master_university_id):
        raise universities.UniversityNotFoundError(master_university_id)
    params = {"master_university_id": master_university_id}
    async with engine.connect() as conn:
        alumni = (await conn.execute(_COUNT_ALUMNI, params)).scalar_one()
        if alumni:
            raise UniversityHasAlumniError(master_university_id, alumni)
        chunk_rows = (await conn.execute(_SELECT_ALL_CHUNKS, params)).all()

    synced_ids = [row.chunk_id for row in chunk_rows if row.pinecone_status == "synced"]
    await _delete_synced_vectors(settings, synced_ids)  # Pinecone first — raises on failure

    try:
        async with engine.begin() as conn:
            chunks = (await conn.execute(_DELETE_ALL_CHUNKS, params)).rowcount
            pdfs = (await conn.execute(_DELETE_ALL_PDFS, params)).rowcount
            urls = (await conn.execute(_DELETE_ALL_URLS, params)).rowcount
            deltas = (await conn.execute(_DELETE_ALL_DELTAS, params)).rowcount
            await conn.execute(_DELETE_UNIVERSITY, params)
    except Exception as exc:
        orphaned, orphan_error = await _mark_orphaned_best_effort(engine, synced_ids)
        detail = f"; marking rows orphaned also failed ({orphan_error})" if orphan_error else ""
        return DeleteEntityReport(
            master_university_id=master_university_id,
            vectors_deleted=len(synced_ids),
            orphaned_marked=orphaned,
            success=False,
            error=(
                f"Postgres delete failed after {len(synced_ids)} vectors were removed: {exc} — "
                f"the affected chunks are marked orphaned; run Purge to finish{detail}"
            ),
        )

    return DeleteEntityReport(
        master_university_id=master_university_id,
        vectors_deleted=len(synced_ids),
        chunks_deleted=chunks,
        pdfs_deleted=pdfs,
        urls_deleted=urls,
        deltas_deleted=deltas,
        success=True,
    )


async def purge_university(
    engine: AsyncEngine, settings: Settings, redis: Redis, master_university_id: str
) -> PurgeReport:
    """Clean Up / Purge: hard-delete retired content, Pinecone-first.

    Chunks already marked orphaned skip the Pinecone step (their vectors are
    gone) — this is how a previous partial failure gets finished. When the
    Pinecone delete itself fails, every targeted row is stamped
    purge_failed_at (durable retry trace) and nothing is deleted anywhere;
    the rows stay purgeable, so re-running Purge retries them.
    """
    if not await universities.university_exists(engine, master_university_id):
        raise universities.UniversityNotFoundError(master_university_id)
    params = {"master_university_id": master_university_id}
    async with engine.connect() as conn:
        chunk_rows = (await conn.execute(_SELECT_PURGEABLE_CHUNKS, params)).all()

    all_ids = [row.chunk_id for row in chunk_rows]
    synced_ids = [row.chunk_id for row in chunk_rows if row.pinecone_status == "synced"]
    try:
        await _delete_synced_vectors(settings, synced_ids)  # Pinecone first
    except AdminActionNotConfiguredError:
        raise  # a missing API key is a setup problem, not a retryable purge failure
    except Exception as exc:
        marked, mark_error = await _mark_purge_failed_best_effort(engine, synced_ids)
        detail = f"; stamping purge_failed_at also failed ({mark_error})" if mark_error else ""
        return PurgeReport(
            master_university_id=master_university_id,
            purge_failed_marked=marked,
            success=False,
            error=(
                f"Pinecone delete failed before any row was removed: {exc} — "
                f"{marked} chunks stamped purge_failed_at; re-run Purge to retry{detail}"
            ),
        )

    try:
        async with engine.begin() as conn:
            chunks = (
                (await conn.execute(_DELETE_CHUNKS, {"chunk_ids": all_ids})).rowcount
                if all_ids
                else 0
            )
            pdfs = (await conn.execute(_DELETE_REMOVED_PDFS_UNREFERENCED, params)).rowcount
            urls = (await conn.execute(_DELETE_REMOVED_URLS, params)).rowcount
    except Exception as exc:
        orphaned, orphan_error = await _mark_orphaned_best_effort(engine, synced_ids)
        detail = f"; marking rows orphaned also failed ({orphan_error})" if orphan_error else ""
        return PurgeReport(
            master_university_id=master_university_id,
            vectors_deleted=len(synced_ids),
            orphaned_marked=orphaned,
            success=False,
            error=(
                f"Postgres purge failed after {len(synced_ids)} vectors were removed: {exc} — "
                f"the affected chunks are marked orphaned; re-run Purge to finish{detail}"
            ),
        )

    await search_cache.invalidate_university(redis, master_university_id)
    return PurgeReport(
        master_university_id=master_university_id,
        vectors_deleted=len(synced_ids),
        chunks_deleted=chunks,
        pdfs_deleted=pdfs,
        urls_deleted=urls,
        success=True,
    )


async def delete_alumni_profile(
    engine: AsyncEngine, settings: Settings, alumni_id: str
) -> DeleteAlumniProfileReport:
    """Delete Alumni Profile: an immediate hard delete, never the flag-first
    pattern used elsewhere — this is personal data, so it must support a
    right-to-erasure request in one call. Pinecone vector deleted and
    fetch-back confirmed FIRST; only then one Postgres transaction unlinks
    any alumni_batches row still pointing at this alumni_id (kept as a
    historical, already-PII-redacted review record, not cascaded — see
    _UNLINK_ALUMNI_BATCHES) and deletes the alumni_profiles row itself.
    """
    async with engine.connect() as conn:
        exists = (await conn.execute(_ALUMNI_PROFILE_EXISTS, {"alumni_id": alumni_id})).first()
    if not exists:
        raise AlumniProfileNotFoundError(alumni_id)

    await _delete_alumni_vector(settings, alumni_id)  # Pinecone first — raises on failure

    try:
        async with engine.begin() as conn:
            batches_unlinked = (
                await conn.execute(_UNLINK_ALUMNI_BATCHES, {"alumni_id": alumni_id})
            ).rowcount
            await conn.execute(_DELETE_ALUMNI_PROFILE, {"alumni_id": alumni_id})
    except Exception as exc:
        _, orphan_error = await _stamp_best_effort_single(
            engine, _MARK_ALUMNI_PROFILE_ORPHANED, alumni_id
        )
        detail = f"; marking the row orphaned also failed ({orphan_error})" if orphan_error else ""
        return DeleteAlumniProfileReport(
            alumni_id=alumni_id,
            success=False,
            error=(
                f"Postgres delete failed after the Pinecone vector was removed: {exc} — "
                f"the row is marked orphaned; retrying this delete will finish it{detail}"
            ),
        )

    return DeleteAlumniProfileReport(
        alumni_id=alumni_id, batches_unlinked=batches_unlinked, success=True
    )


async def _stamp_best_effort_single(
    engine: AsyncEngine, statement: Any, alumni_id: str
) -> tuple[bool, str | None]:
    try:
        async with engine.begin() as conn:
            await conn.execute(statement, {"alumni_id": alumni_id})
    except Exception as exc:
        return False, str(exc)
    return True, None


def _delete_approved_corpus_vectors_sync(settings: Settings, corpus_ids: list[str]) -> None:
    """Same confirmation pattern as _delete_vectors_sync (Delete Entity),
    just pointed at the approved-recommendations index instead of the
    university one -- vector id is approved_recommendations.id directly,
    exactly as written by approved_corpus.py's own
    _upsert_corpus_embedding_sync."""
    index = Pinecone(api_key=settings.pinecone_api_key).Index(
        settings.pinecone_approved_corpus_index
    )
    for start in range(0, len(corpus_ids), PINECONE_DELETE_BATCH_SIZE):
        index.delete(ids=corpus_ids[start : start + PINECONE_DELETE_BATCH_SIZE])

    remaining = corpus_ids
    for wait in (*PINECONE_DELETE_CONFIRM_WAITS_SECONDS, None):
        remaining = _still_present(index, remaining)
        if not remaining:
            return
        if wait is None:
            raise PineconeDeleteError(
                f"{len(remaining)} approved-recommendation vectors still present after "
                f"delete and {len(PINECONE_DELETE_CONFIRM_WAITS_SECONDS)} confirmation "
                f"retries (e.g. {remaining[:5]}) — aborting before any Postgres delete"
            )
        time.sleep(wait)


async def _delete_approved_corpus_vectors(settings: Settings, corpus_ids: list[str]) -> None:
    """Pinecone FIRST. Raises before any Postgres row is touched on failure."""
    if not corpus_ids:
        return
    if not settings.pinecone_api_key:
        raise AdminActionNotConfiguredError("PINECONE_API_KEY")
    await asyncio.to_thread(_delete_approved_corpus_vectors_sync, settings, corpus_ids)


async def delete_student_submission(
    engine: AsyncEngine, settings: Settings, submission_id: str
) -> DeleteStudentSubmissionReport:
    """Delete a lead (student_submissions row) and everything that depends on
    it, Pinecone-first. Unlike Delete Entity/Purge, there is only one kind of
    real vector in play: any approved_recommendations row this submission's
    AI responses ever produced (the 3rd matching tier's corpus -- see
    approved_corpus.py). Every other dependent table
    (student_submission_recommendations, student_submission_ai_responses,
    ai_response_candidate_reviews, student_submission_contacts,
    student_submission_documents, and approved_recommendations itself) has a
    real ON DELETE CASCADE straight to student_submissions (docs/schema.sql)
    -- one DELETE FROM student_submissions removes all of them in a single
    Postgres transaction, so no separate per-table DELETE statement is
    needed once the Pinecone vectors are confirmed gone.

    Raw uploaded documents (student_submission_documents.storage_path, R2 or
    CRM) are NOT cleaned up here -- FileStorage has no delete capability yet
    (deliberately minimal, see file_storage.py's own docstring); their
    Postgres rows are removed by cascade, but the underlying stored file is
    not. A known, accepted gap, not an oversight."""
    async with engine.connect() as conn:
        exists = (await conn.execute(_SUBMISSION_EXISTS, {"submission_id": submission_id})).first()
    if not exists:
        raise SubmissionNotFoundError(submission_id)

    async with engine.connect() as conn:
        corpus_rows = (
            await conn.execute(
                _SELECT_SYNCED_APPROVED_RECOMMENDATION_IDS_FOR_SUBMISSION,
                {"submission_id": submission_id},
            )
        ).all()
    corpus_ids = [row.id for row in corpus_rows]

    # Pinecone first — raises before any Postgres row is touched on failure
    await _delete_approved_corpus_vectors(settings, corpus_ids)

    try:
        async with engine.begin() as conn:
            await conn.execute(_DELETE_STUDENT_SUBMISSION, {"submission_id": submission_id})
    except Exception as exc:
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    _MARK_APPROVED_RECOMMENDATIONS_ORPHANED_FOR_SUBMISSION,
                    {"submission_id": submission_id},
                )
            orphan_error: str | None = None
        except Exception as mark_exc:
            orphan_error = str(mark_exc)
        detail = (
            f"; marking the approved-corpus rows orphaned also failed ({orphan_error})"
            if orphan_error
            else ""
        )
        return DeleteStudentSubmissionReport(
            submission_id=submission_id,
            approved_corpus_vectors_deleted=len(corpus_ids),
            success=False,
            error=(
                f"Postgres delete failed after {len(corpus_ids)} approved-recommendation "
                f"vectors were removed: {exc} — the affected rows are marked orphaned; "
                f"retrying this delete will finish it{detail}"
            ),
        )

    return DeleteStudentSubmissionReport(
        submission_id=submission_id,
        approved_corpus_vectors_deleted=len(corpus_ids),
        success=True,
    )
