"""Redis cache for matching.py's pre-reasoning (hard-filter + vector-search)
result only -- never the LLM reasoning text, which is always re-run fresh on
every call regardless of cache status (Sprint 8 Part A, docs/roadmap.md, key
convention in §4.4).

`search:{sha256(student profile)}` -> JSON {"path": ..., "candidates": [...]}.
`univ:{master_university_id}:index` -> a Redis SET of every search:{hash} key
whose computation considered that university a hard-filter-qualifying
candidate (not just ones that made the final cut -- see matching.py's
_compute_path_and_candidates for why the qualifying pool, not just the final
list, is indexed). This is an INVALIDATION INDEX, not a second content cache:
on a university write, every listed search key is deleted, then the index
set itself is deleted.

Redis itself IS reused via app.state.clients.redis, unlike this codebase's
Pinecone clients (built fresh per call everywhere) -- that's the existing
established pattern specifically for Redis (scrape_lock.py, upload_status.py).

Redis-down handling deliberately deviates from scrape_lock.py/upload_status.py,
which let a Redis error propagate: this cache sits directly in the student-
facing search path, where a bare performance optimization taking the whole
feature down is a worse outcome than an uncached, slightly slower response.
get()/set()/invalidate_university() each catch RedisError specifically and
degrade to a no-op (logged), scoped narrowly to these cache calls only --
never swallowing a real hard-filter/Pinecone/reasoning failure.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import TYPE_CHECKING

from redis.asyncio import Redis
from redis.exceptions import RedisError

if TYPE_CHECKING:
    # NOT a top-level runtime import: matching_ranking -> widget ->
    # alumni_extraction -> pdf_sections -> pdf_sources -> universities ->
    # search_cache -> matching_ranking is a real circular import (found via
    # a direct `import app.services.matching_reasoning` in a diagnostic
    # script, back when CandidateInput lived in that since-split module --
    # app.main happens to import things in an order that never triggers it
    # today, which is exactly why this is dangerous: it depends on import
    # order, not on anything guaranteed). get() below does the real import
    # lazily, inside the function, where matching_ranking is always already
    # fully initialized by call time.
    from app.services.matching_ranking import CandidateInput

logger = logging.getLogger(__name__)

# Event-driven invalidation (see invalidate_university) is the real mechanism;
# this is a backstop only, for the residual "a university newly becomes
# hard-filter-eligible for a query that previously excluded it" gap (that
# university was never part of any qualifying pool, so it was never indexed,
# so its own later write can't invalidate a stale result it was never linked
# to) or any invalidation-wiring bug. University content changes (scrapes,
# manual edits) happen on a days-to-weeks cadence in this project, not
# continuously, so a day keeps same-day repeat queries fast while bounding
# staleness from either gap to at most a day, not indefinitely.
SEARCH_CACHE_TTL_SECONDS = 24 * 60 * 60


# Bump whenever what a cached entry CONTAINS changes (e.g. which grounding
# chunks a candidate carries), so entries written by older code are simply
# never read again instead of being served for the rest of the 24 h TTL.
# v2: candidates now also carry intake / career grounding chunks.
# v3: alumni threshold 0.78 -> 0.75 and tolerant nationality matching, so the
# same profile can now return different (alumni-backed) candidates.
SEARCH_CACHE_VERSION = 3


# StudentProfilePayload fields that never change which candidates are found: contact
# details, and the per-submission id and triage priority. Leaving them out lets students
# with the same profile share one entry. Add a field here only if matching never reads it.
FIELDS_NOT_IN_KEY = frozenset({"name", "email", "phone", "submission_id", "priority"})


def cache_key(student_json: str) -> str:
    """student_json must already exclude fields irrelevant to matching (see
    matching.py's call site) -- this function only hashes what it's given."""
    digest = hashlib.sha256(student_json.encode()).hexdigest()
    return f"search:v{SEARCH_CACHE_VERSION}:{digest}"


def _index_key(master_university_id: str) -> str:
    return f"univ:{master_university_id}:index"


async def get(redis: Redis, key: str) -> tuple[str, list[CandidateInput]] | None:
    """None means a genuine cache miss OR Redis is unavailable -- the caller
    always falls through to a fresh compute either way, so the two are never
    distinguished here."""
    try:
        raw = await redis.get(key)
    except RedisError:
        logger.warning(
            "search cache GET failed (Redis unavailable?) -- falling through to a fresh compute",
            exc_info=True,
        )
        return None
    if raw is None:
        return None
    from app.services.matching_ranking import CandidateInput  # see the TYPE_CHECKING note above

    data = json.loads(raw)
    candidates = [CandidateInput(**c) for c in data["candidates"]]
    return data["path"], candidates


async def set(
    redis: Redis,
    key: str,
    path: str,
    candidates: list[CandidateInput],
    university_ids: set[str],
) -> None:
    """Writes the search:{hash} entry and adds it to every listed university's
    invalidation index. university_ids is the full hard-filter-qualifying
    pool for this request (every stage), not just the final candidate list --
    see matching.py's _compute_path_and_candidates."""
    value = json.dumps({"path": path, "candidates": [c.model_dump() for c in candidates]})
    try:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.set(key, value, ex=SEARCH_CACHE_TTL_SECONDS)
            for university_id in university_ids:
                pipe.sadd(_index_key(university_id), key)
                pipe.expire(_index_key(university_id), SEARCH_CACHE_TTL_SECONDS)
            await pipe.execute()
    except RedisError:
        # the fresh result was already computed and is still returned to this
        # request -- a failed cache write only means the NEXT request also
        # recomputes fresh, not that this one fails
        logger.warning(
            "search cache SET failed (Redis unavailable?) -- result still returned, "
            "just not cached",
            exc_info=True,
        )


async def invalidate_all(redis: Redis) -> None:
    """Drop every cached search result (and every per-university index).

    For a write that changes which precedent a student can match against
    rather than one university's own data: an alumni profile being stored,
    deleted or re-synced, or a counsellor-approved recommendation being added
    or withdrawn. Those add or remove a candidate for the SAME cached query,
    so without this a profile searched before the precedent existed keeps
    getting the old no-precedent answer until the 24 h TTL runs out (real
    report: an identical profile was already stored as alumni, yet matching
    kept returning plain university-fallback results). Rare, admin-driven
    writes, and a cached entry is only the pre-reasoning result, so a full
    flush costs one recompute per query."""
    try:
        doomed: list[str] = []
        async for key in redis.scan_iter(match="search:*", count=500):
            doomed.append(key)
        async for key in redis.scan_iter(match="univ:*:index", count=500):
            doomed.append(key)
        if doomed:
            await redis.delete(*doomed)
    except RedisError:
        logger.warning(
            "search cache full invalidation failed (Redis unavailable?) -- stale results may "
            "persist until the %ds TTL backstop expires",
            SEARCH_CACHE_TTL_SECONDS,
            exc_info=True,
        )


async def invalidate_university(redis: Redis, master_university_id: str) -> None:
    """Call after any write that changes a university's live, queryable data
    (see matching.py's plan: run_cutover, update_requirements,
    purge_university -- NOT the staging-only PDF/section flag/restore/select
    functions, which don't change anything live until the next cutover)."""
    index_key = _index_key(master_university_id)
    try:
        search_keys = await redis.smembers(index_key)
        if search_keys:
            await redis.delete(*search_keys)
        await redis.delete(index_key)
    except RedisError:
        # worst case: this university's stale cached results linger until the
        # TTL backstop expires, not forever -- never let this block the write
        # that was already committed to Postgres/Pinecone
        logger.warning(
            "search cache invalidation failed for %s (Redis unavailable?) -- "
            "stale results may persist until the %ds TTL backstop expires",
            master_university_id,
            SEARCH_CACHE_TTL_SECONDS,
            exc_info=True,
        )
