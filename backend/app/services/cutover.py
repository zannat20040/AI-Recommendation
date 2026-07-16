"""Cutover: promote staged chunks AND the staged metadata delta to live, atomically.

One Postgres transaction performs the whole promotion:
- current 'scraped' chunks  -> 'flagged'  (retired, purgeable later)
- current 'staging' chunks  -> 'scraped'  (the new live set)
- the newest unapplied university_metadata_staging delta -> the live
  university_metadata row (stamped applied_at in the same transaction)

Status vocabulary is CLAUDE.md's: staging | scraped | flagged only.

Safety order: all UPDATEs run in ONE transaction that is held open while the
same chunk status flip is applied to the Pinecone vector metadata and
CONFIRMED by fetching the vectors back. Postgres commits only after Pinecone
is confirmed; any failure reverts the Pinecone metadata to its pre-flip
values and rolls the transaction back — chunks and the metadata row move
together or not at all. The flip is retried up to CUTOVER_MAX_ATTEMPTS times;
a failed cutover leaves both stores exactly as they were.

The flip is PER-SOURCE: only live chunks whose source (url / pdf section)
has fresh staging chunks are retired — sources not in the pending batch keep
their live content, which is what lets a selective scrape cut over on its
own. A full scrape stages every source, making the flip university-wide as
before. The completeness check gates the pending generation: no URL may be
marked retry-needed, no staging chunk may be orphaned in Pinecone, the batch
must be non-empty, and the newest staged delta must be applicable — its
delta check succeeded and its recorded "current" values still match the live
row. Human review of a staged delta happens BEFORE triggering cutover; a
stale or failed delta blocks the cutover, it is never silently skipped.

Crash recovery: when the enqueue endpoint takes over a stale lock left by a
dead task (a previous run died mid-flip), the new run first reconciles
Pinecone with Postgres — check_and_heal_consistency heals drifted vector
statuses in place, downgrades vanished staging vectors to orphaned, and
blocks (with a report) on vanished live vectors. No manual diagnostic
scripts required.
"""

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any

from pinecone import Pinecone
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.config import Settings
from app.services.metadata_delta import ExtractedUniversityMetadata

# the only columns a staged delta may touch on the live row (guards the
# dynamic UPDATE against junk field names in JSONB)
ALLOWED_METADATA_FIELDS = frozenset(ExtractedUniversityMetadata.model_fields)

CUTOVER_MAX_ATTEMPTS = 3
CUTOVER_RETRY_WAITS_SECONDS = (2.0, 5.0)  # waits between the 3 total attempts
PINECONE_FETCH_BATCH_SIZE = 100
# Pinecone serverless writes are eventually consistent: poll the fetch-back
# confirmation with these waits (~15s total patience) before declaring a
# flip unconfirmed — mirrors admin_actions.PINECONE_DELETE_CONFIRM_WAITS_SECONDS
PINECONE_CONFIRM_WAITS_SECONDS = (1.0, 2.0, 4.0, 8.0)


class CutoverNotConfiguredError(Exception):
    def __init__(self, missing: str) -> None:
        super().__init__(f"{missing} is not configured")


class PineconeFlipError(Exception):
    """The Pinecone metadata flip failed or could not be confirmed."""


class DeltaConsistencyError(Exception):
    """The staged metadata delta cannot be applied safely (stale/failed/malformed).

    Raised inside the flip transaction as a last line of defence (the
    completeness check reports the same conditions up front); it is not
    retryable — the delta needs a re-scrape or review, not another attempt.
    """


class _FlipFailed(Exception):
    """Internal: the flip failed after Pinecone was touched — carries the ids to revert."""

    def __init__(self, cause: Exception, statuses: dict[int, str]) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.statuses = statuses  # chunk_id -> status that was being applied


class CompletenessIssue(BaseModel):
    # url_scrape_error | orphaned_chunks | nothing_staged
    # | delta_check_failed | stale_delta | missing_vectors
    kind: str
    detail: str


class CutoverReport(BaseModel):
    master_university_id: str
    completeness_passed: bool
    issues: list[CompletenessIssue] = []
    promoted_chunks: int = 0  # staging -> scraped
    flagged_chunks: int = 0  # scraped -> flagged
    metadata_fields_applied: list[str] = []  # live university_metadata fields updated
    applied_delta_id: int | None = None  # university_metadata_staging row that went live
    consistency: "ConsistencyReport | None" = None  # set when a stale-lock takeover ran the check
    attempts: int = 0
    success: bool
    error: str | None = None


@dataclass
class FlipOutcome:
    flagged: int
    promoted: int
    metadata_fields: list[str]
    applied_delta_id: int | None


class ConsistencyReport(BaseModel):
    """PG-vs-Pinecone reconciliation run before a cutover that took over a stale lock.

    Postgres is the source of truth. Drifted vectors (status metadata differs
    from the chunk row) are healed in place; staging chunks whose vectors are
    gone are marked pinecone_status='orphaned' so the normal completeness
    check blocks with its standard re-scrape guidance; live/flagged chunks
    whose vectors are gone cannot be healed here and are reported.
    """

    checked_vectors: int = 0
    drifted_healed: int = 0
    missing_staging_marked_orphaned: int = 0
    missing_live_chunk_ids: list[int] = []


# Completeness gates the PENDING GENERATION, not the whole whitelist: since
# the flip is per-source (only live chunks of sources being replaced are
# retired), a source without fresh staging chunks simply keeps its live
# content — it is not an error. This is what lets a selective scrape of one
# URL cut over on its own. The roadmap's "every selected source must have a
# successful staged chunk" is read as "selected for the scrape run".
_SELECT_URLS_WITH_SCRAPE_ERROR = text("""
    SELECT url FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id AND status = 'active'
      AND last_scrape_error IS NOT NULL
    ORDER BY id
    """)

_COUNT_ORPHANED_STAGING = text("""
    SELECT COUNT(*) FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND status = 'staging' AND superseded_at IS NULL AND pinecone_status = 'orphaned'
    """)

_COUNT_STAGING = text("""
    SELECT COUNT(*) FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND status = 'staging' AND superseded_at IS NULL
    """)

# only the NEWEST delta is ever a cutover candidate: applying an older delta
# after a newer one would move the live row backwards
_SELECT_NEWEST_DELTA = text("""
    SELECT id, proposed_changes, error, applied_at
    FROM university_metadata_staging
    WHERE master_university_id = :master_university_id
    ORDER BY id DESC
    LIMIT 1
    """)

_SELECT_NEWEST_DELTA_FOR_UPDATE = text("""
    SELECT id, proposed_changes, error, applied_at
    FROM university_metadata_staging
    WHERE master_university_id = :master_university_id
    ORDER BY id DESC
    LIMIT 1
    FOR UPDATE
    """)

_LIVE_METADATA_COLUMNS = """
    min_ielts_required, min_pte_required, min_ielts_equivalent_required,
    min_cgpa_required, moi_allowed, ielts_equivalent_allowed,
    average_tuition_fee_annual_gbp, average_living_cost_annual_gbp,
    scholarship_available, max_study_gap_years
    """

_SELECT_LIVE_METADATA = text(f"""
    SELECT {_LIVE_METADATA_COLUMNS} FROM university_metadata
    WHERE master_university_id = :master_university_id
    """)

_SELECT_LIVE_METADATA_FOR_UPDATE = text(f"""
    SELECT {_LIVE_METADATA_COLUMNS} FROM university_metadata
    WHERE master_university_id = :master_university_id
    FOR UPDATE
    """)

_STAMP_DELTA_APPLIED = text("""
    UPDATE university_metadata_staging SET applied_at = CURRENT_TIMESTAMP
    WHERE id = :delta_id
    """)

# FOR UPDATE: hold the row locks for the whole flip so nothing can change the
# chunk sets between the UPDATEs and the commit. Superseded staging chunks are
# excluded — cutover promotes only the newest batch; superseded rows await Purge.
#
# The flip is PER-SOURCE: live ('scraped') chunks are retired only when their
# source (url / pdf section) has fresh staging chunks replacing them. A full
# scrape stages every source, so every live chunk flips — identical to the old
# whole-university behavior. A selective scrape retires only what it replaces,
# so the other sources' live content survives the cutover untouched.
_SELECT_FLIP_SETS_FOR_UPDATE = text("""
    SELECT chunk_id, status FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND (
        (status = 'staging' AND superseded_at IS NULL)
        OR (status = 'scraped' AND (
             (source_type = 'url' AND source_url IN (
                 SELECT DISTINCT source_url FROM university_chunks
                 WHERE master_university_id = :master_university_id
                   AND status = 'staging' AND superseded_at IS NULL
                   AND source_type = 'url'))
             OR (source_type = 'pdf' AND pdf_section_id IN (
                 SELECT DISTINCT pdf_section_id FROM university_chunks
                 WHERE master_university_id = :master_university_id
                   AND status = 'staging' AND superseded_at IS NULL
                   AND source_type = 'pdf'))
        ))
      )
    ORDER BY chunk_id
    FOR UPDATE
    """)


def _metadata_update_statement(fields: list[str]) -> Any:
    """Dynamic UPDATE over validated field names only (subset of ALLOWED_METADATA_FIELDS)."""
    assignments = ", ".join(f"{field} = :{field}" for field in fields)
    return text(
        f"UPDATE university_metadata SET {assignments}, last_updated = CURRENT_TIMESTAMP "
        "WHERE master_university_id = :master_university_id"
    )


def _parse_proposed_changes(raw: Any) -> dict[str, dict[str, Any]]:
    return json.loads(raw) if isinstance(raw, str) else dict(raw)


def _delta_problems(
    proposed: dict[str, dict[str, Any]], live: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """(unknown fields, stale fields whose live value no longer matches the delta's 'current')."""
    unknown = sorted(set(proposed) - ALLOWED_METADATA_FIELDS)
    stale = sorted(
        field
        for field, change in proposed.items()
        if field in ALLOWED_METADATA_FIELDS and live.get(field) != change.get("current")
    )
    return unknown, stale


_SELECT_CHUNK_SYNC_STATE = text("""
    SELECT chunk_id, status, pinecone_status FROM university_chunks
    WHERE master_university_id = :master_university_id
    ORDER BY chunk_id
    """)

_MARK_CHUNKS_ORPHANED = text("""
    UPDATE university_chunks SET pinecone_status = 'orphaned'
    WHERE chunk_id = ANY(:chunk_ids)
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
    """The pending staging generation must be cleanly promotable.

    Sources WITHOUT fresh staging chunks are fine — the per-source flip
    leaves their live content untouched. What blocks: a source that failed
    its last scrape (needs retry or removal), orphaned staging vectors, an
    empty batch, and an unapplicable metadata delta.
    """
    issues: list[CompletenessIssue] = []
    params = {"master_university_id": master_university_id}
    async with engine.connect() as conn:
        for url in (await conn.execute(_SELECT_URLS_WITH_SCRAPE_ERROR, params)).scalars():
            issues.append(
                CompletenessIssue(
                    kind="url_scrape_error",
                    detail=f"whitelisted url {url!r} failed its last scrape and needs a retry",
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
        issues.extend(await _check_delta_applicable(conn, params))
    return issues


async def _check_delta_applicable(
    conn: AsyncConnection, params: dict[str, str]
) -> list[CompletenessIssue]:
    """The newest staged delta must be cleanly applicable (or already applied/absent).

    A failed delta check or a stale delta blocks the cutover up front — the
    metadata flip is part of the same transaction as the chunk flip, so a
    delta that cannot go live means the cutover cannot run at all.
    """
    row = (await conn.execute(_SELECT_NEWEST_DELTA, params)).mappings().first()
    if row is None or row["applied_at"] is not None:
        return []  # nothing staged, or the newest delta already went live
    if row["error"] is not None:
        return [
            CompletenessIssue(
                kind="delta_check_failed",
                detail=(
                    f"the newest staged delta (id {row['id']}) records a failed "
                    "delta check — re-scrape before cutover"
                ),
            )
        ]
    proposed = _parse_proposed_changes(row["proposed_changes"])
    if not proposed:
        return []
    live = (await conn.execute(_SELECT_LIVE_METADATA, params)).mappings().first()
    unknown, stale = _delta_problems(proposed, dict(live or {}))
    issues = []
    if unknown:
        issues.append(
            CompletenessIssue(
                kind="stale_delta",
                detail=f"staged delta (id {row['id']}) proposes unknown fields: {unknown}",
            )
        )
    if stale:
        issues.append(
            CompletenessIssue(
                kind="stale_delta",
                detail=(
                    f"staged delta (id {row['id']}) is stale for {stale}: the live "
                    "metadata changed since the delta was computed — re-scrape and "
                    "re-review before cutover"
                ),
            )
        )
    return issues


def _fetch_vector_statuses_sync(settings: Settings, chunk_ids: list[int]) -> dict[int, str | None]:
    """chunk_id -> status metadata of its Pinecone vector; None = vector is missing."""
    index = Pinecone(api_key=settings.pinecone_api_key).Index(settings.pinecone_university_index)
    statuses: dict[int, str | None] = {}
    vector_ids = [str(chunk_id) for chunk_id in chunk_ids]
    for start in range(0, len(vector_ids), PINECONE_FETCH_BATCH_SIZE):
        batch = vector_ids[start : start + PINECONE_FETCH_BATCH_SIZE]
        fetched = index.fetch(ids=batch).vectors
        for vector_id in batch:
            vector = fetched.get(vector_id)
            statuses[int(vector_id)] = (
                None if vector is None else (vector.metadata or {}).get("status")
            )
    return statuses


async def check_and_heal_consistency(
    engine: AsyncEngine, settings: Settings, master_university_id: str
) -> ConsistencyReport:
    """Reconcile Pinecone vector status metadata with Postgres (the source of truth).

    Run before a cutover that took over a stale lock: the previous run died
    mid-flip, so some vectors may carry a status the rolled-back transaction
    never committed. Drift is healed in place (write PG's status, confirmed
    by fetch-back); missing vectors are downgraded per the report docstring.
    """
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                _SELECT_CHUNK_SYNC_STATE, {"master_university_id": master_university_id}
            )
        ).all()
    synced = [row for row in rows if row.pinecone_status == "synced"]
    if not synced:
        return ConsistencyReport()

    actual = await asyncio.to_thread(
        _fetch_vector_statuses_sync, settings, [row.chunk_id for row in synced]
    )
    drifted = {
        row.chunk_id: row.status
        for row in synced
        if actual[row.chunk_id] is not None and actual[row.chunk_id] != row.status
    }
    missing = [row for row in synced if actual[row.chunk_id] is None]

    if drifted:
        await asyncio.to_thread(_set_pinecone_status_sync, settings, drifted, True)

    missing_staging = [row.chunk_id for row in missing if row.status == "staging"]
    if missing_staging:
        async with engine.begin() as conn:
            await conn.execute(_MARK_CHUNKS_ORPHANED, {"chunk_ids": missing_staging})

    return ConsistencyReport(
        checked_vectors=len(synced),
        drifted_healed=len(drifted),
        missing_staging_marked_orphaned=len(missing_staging),
        missing_live_chunk_ids=[row.chunk_id for row in missing if row.status != "staging"],
    )


def apply_vector_statuses_sync(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
    """Public seam for other admin actions (e.g. Remove Link's flag cascade)."""
    _set_pinecone_status_sync(settings, statuses, confirm)


def _unconfirmed_statuses(
    index: Any, expected: dict[str, str]
) -> dict[str, tuple[str, str | None]]:
    """vector id -> (expected status, observed status or None if missing) for
    every vector whose fetched state does not yet reflect the write."""
    problems: dict[str, tuple[str, str | None]] = {}
    vector_ids = list(expected)
    for start in range(0, len(vector_ids), PINECONE_FETCH_BATCH_SIZE):
        batch = vector_ids[start : start + PINECONE_FETCH_BATCH_SIZE]
        fetched = index.fetch(ids=batch).vectors
        for vector_id in batch:
            vector = fetched.get(vector_id)
            observed = None if vector is None else (vector.metadata or {}).get("status")
            if vector is None or observed != expected[vector_id]:
                problems[vector_id] = (expected[vector_id], observed)
    return problems


def _set_pinecone_status_sync(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
    """Apply status metadata to vectors; with confirm, fetch back and verify each one.

    Pinecone serverless writes are eventually consistent — a fetch issued
    immediately after a write can return the pre-write state for a few
    seconds (observed live for deletes on 2026-07-16, same lag applies to
    metadata updates). Confirmation therefore polls with bounded backoff;
    only vectors that never converge fail the flip.
    """
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_university_index)
    for chunk_id, status in statuses.items():
        index.update(id=str(chunk_id), set_metadata={"status": status})
    if not confirm:
        return
    expected = {str(chunk_id): status for chunk_id, status in statuses.items()}
    for wait in (*PINECONE_CONFIRM_WAITS_SECONDS, None):
        problems = _unconfirmed_statuses(index, expected)
        if not problems:
            return
        if wait is None:
            details = "; ".join(
                (
                    f"vector {vector_id} is missing from Pinecone"
                    if observed is None
                    else (
                        f"vector {vector_id} status is {observed!r} after the flip, "
                        f"expected {wanted!r}"
                    )
                )
                for vector_id, (wanted, observed) in list(problems.items())[:5]
            )
            raise PineconeFlipError(
                f"{len(problems)} vectors unconfirmed after "
                f"{len(PINECONE_CONFIRM_WAITS_SECONDS)} confirmation retries: {details}"
            )
        time.sleep(wait)
        # only the laggards get re-checked on the next poll
        expected = {vector_id: wanted for vector_id, (wanted, _) in problems.items()}


async def _apply_staged_delta(
    conn: AsyncConnection, master_university_id: str
) -> tuple[list[str], int | None]:
    """Apply the newest unapplied staged delta to the live row, inside the flip transaction.

    Re-validates everything the completeness check reported on, because the
    world may have changed between the check and the flip — a delta that is
    no longer cleanly applicable raises DeltaConsistencyError and rolls the
    whole cutover back, chunks included.
    """
    params = {"master_university_id": master_university_id}
    row = (await conn.execute(_SELECT_NEWEST_DELTA_FOR_UPDATE, params)).mappings().first()
    if row is None or row["applied_at"] is not None:
        return [], None
    if row["error"] is not None:
        raise DeltaConsistencyError(
            f"the newest staged delta (id {row['id']}) records a failed delta check"
        )
    proposed = _parse_proposed_changes(row["proposed_changes"])
    if not proposed:
        return [], None

    live = (await conn.execute(_SELECT_LIVE_METADATA_FOR_UPDATE, params)).mappings().first()
    if live is None:
        raise DeltaConsistencyError(f"university {master_university_id!r} row is gone")
    unknown, stale = _delta_problems(proposed, dict(live))
    if unknown:
        raise DeltaConsistencyError(f"staged delta proposes unknown fields: {unknown}")
    if stale:
        raise DeltaConsistencyError(
            f"staged delta is stale for {stale}: live metadata changed since it was computed"
        )

    fields = sorted(proposed)
    await conn.execute(
        _metadata_update_statement(fields),
        {field: proposed[field]["proposed"] for field in fields} | params,
    )
    await conn.execute(_STAMP_DELTA_APPLIED, {"delta_id": row["id"]})
    return fields, row["id"]


async def _flip_once(
    engine: AsyncEngine, settings: Settings, master_university_id: str
) -> FlipOutcome:
    """One flip attempt: chunk statuses + metadata delta in ONE transaction.

    Postgres commits only after the Pinecone flip is confirmed, so a failure
    anywhere rolls back chunks and metadata together.
    """
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                _SELECT_FLIP_SETS_FOR_UPDATE, {"master_university_id": master_university_id}
            )
        ).all()
        to_flag = [row.chunk_id for row in rows if row.status == "scraped"]
        to_promote = [row.chunk_id for row in rows if row.status == "staging"]

        metadata_fields, applied_delta_id = await _apply_staged_delta(conn, master_university_id)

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
            # propagating rolls the transaction back (metadata apply included);
            # the caller reverts Pinecone
            raise _FlipFailed(exc, statuses) from exc
        # transaction commits here — after Pinecone confirmed
    return FlipOutcome(
        flagged=len(to_flag),
        promoted=len(to_promote),
        metadata_fields=metadata_fields,
        applied_delta_id=applied_delta_id,
    )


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
    engine: AsyncEngine,
    settings: Settings,
    master_university_id: str,
    verify_consistency: bool = False,
) -> CutoverReport:
    if not settings.pinecone_api_key:
        raise CutoverNotConfiguredError("PINECONE_API_KEY")

    consistency: ConsistencyReport | None = None
    if verify_consistency:
        try:
            consistency = await check_and_heal_consistency(engine, settings, master_university_id)
        except Exception as exc:
            # e.g. a Pinecone timeout mid-scan. Nothing has flipped and a partial
            # heal is harmless (it writes PG-truth statuses, idempotently), so a
            # structured failure report is enough — re-triggering retries the scan.
            return CutoverReport(
                master_university_id=master_university_id,
                completeness_passed=False,
                success=False,
                error=(
                    f"crash-recovery consistency check failed before any flip: {exc} "
                    "— nothing was flipped; re-trigger the cutover to retry"
                ),
            )
        if consistency.missing_live_chunk_ids:
            return CutoverReport(
                master_university_id=master_university_id,
                completeness_passed=False,
                issues=[
                    CompletenessIssue(
                        kind="missing_vectors",
                        detail=(
                            f"{len(consistency.missing_live_chunk_ids)} live/flagged chunks "
                            "have no Pinecone vector and cannot be healed by a metadata "
                            "write — re-embed or purge them before cutover"
                        ),
                    )
                ],
                consistency=consistency,
                success=False,
                error="consistency check found unhealable missing vectors — nothing was flipped",
            )

    issues = await check_completeness(engine, master_university_id)
    if issues:
        return CutoverReport(
            master_university_id=master_university_id,
            completeness_passed=False,
            issues=issues,
            consistency=consistency,
            success=False,
            error="completeness check failed — nothing was flipped",
        )

    last_error = ""
    for attempt in range(1, CUTOVER_MAX_ATTEMPTS + 1):
        try:
            outcome = await _flip_once(engine, settings, master_university_id)
        except _FlipFailed as failed:
            last_error = str(failed.cause)
            revert_error = await _revert_pinecone(settings, failed.statuses)
            if revert_error is not None:
                # both the flip and its revert failed: stop retrying and surface
                # loudly — Pinecone may disagree with Postgres until re-synced
                return CutoverReport(
                    master_university_id=master_university_id,
                    completeness_passed=True,
                    consistency=consistency,
                    attempts=attempt,
                    success=False,
                    error=(
                        f"flip failed ({last_error}) AND the Pinecone revert failed "
                        f"({revert_error}) — the next cutover will take over the "
                        "stale state and reconcile Pinecone automatically"
                    ),
                )
        except DeltaConsistencyError as exc:
            # not retryable: the delta needs a re-scrape/review, not another attempt.
            # The transaction rolled back, so chunks and metadata are untouched.
            return CutoverReport(
                master_university_id=master_university_id,
                completeness_passed=True,
                consistency=consistency,
                attempts=attempt,
                success=False,
                error=f"metadata delta cannot be applied: {exc} — nothing was flipped",
            )
        except Exception as exc:  # Postgres-side failure: nothing in Pinecone to revert
            last_error = str(exc)
        else:
            return CutoverReport(
                master_university_id=master_university_id,
                completeness_passed=True,
                promoted_chunks=outcome.promoted,
                flagged_chunks=outcome.flagged,
                metadata_fields_applied=outcome.metadata_fields,
                applied_delta_id=outcome.applied_delta_id,
                consistency=consistency,
                attempts=attempt,
                success=True,
            )
        if attempt < CUTOVER_MAX_ATTEMPTS:
            await asyncio.sleep(CUTOVER_RETRY_WAITS_SECONDS[attempt - 1])

    return CutoverReport(
        master_university_id=master_university_id,
        completeness_passed=True,
        consistency=consistency,
        attempts=CUTOVER_MAX_ATTEMPTS,
        success=False,
        error=f"cutover failed after {CUTOVER_MAX_ATTEMPTS} attempts: {last_error}",
    )
