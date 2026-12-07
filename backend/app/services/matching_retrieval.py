"""Query text + embedding (the student side of the vector search) and every
Pinecone query call site the matching engine makes, plus the fuzzy program-
match re-rank (Sprint 8 Part B) that turns a raw university-chunk pool into
final grounding-chunk text for the reasoning call.

EMBED_TASK_QUERY (Gemini's equivalent of the e5 model's search-query mode)
is used deliberately, distinct from EMBED_TASK_DOCUMENT, which every
indexing call site (alumni_story.py, approved_corpus.py, scraping.py) uses
-- this is the first place in this codebase that ever needed the
query-mode counterpart. 2026-10: embedding moved from Pinecone's hosted
inference to Gemini directly (app/services/gemini_embed.py) -- see that
module's docstring for why; _embed_query is now natively async (the
Gemini client's own async method), no asyncio.to_thread needed for it.

Pinecone query calls run in their own thread pool (in_query_thread) and share one
cached Index handle per index (_get_index): building a client and resolving
an Index per call cost 2-45 s each, a reused handle answers in about 0.4 s."""

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Any

from pinecone import Pinecone
from rapidfuzz import fuzz
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.gemini_embed import EMBED_TASK_QUERY, get_shared_embedder
from app.services.llm import get_shared_structured_llm
from app.services.matching_constants import (
    ALUMNI_TOP_K,
    APPROVED_RECOMMENDATION_TOP_K,
    PER_CANDIDATE_CHUNK_TOP_K,
    PER_CANDIDATE_RERANK_POOL_TOP_K,
    PROGRAM_TAG_MISMATCH_PENALTY,
    PROGRAM_TAG_MISMATCH_THRESHOLD,
    UNIVERSITY_RAW_QUERY_TOP_K,
)
from app.services.matching_content_fetch import ChunkContent, get_chunks_by_ids
from app.services.widget import StudentProfilePayload

logger = logging.getLogger(__name__)


def _query_text(student: StudentProfilePayload) -> str:
    parts = [
        f"A student with a {student.previous_degree_level} in {student.previous_major} "
        f"seeking a {student.desired_degree_level}"
        + (f" in {student.desired_course}" if student.desired_course else "")
        + "."
    ]
    if student.preferred_countries:
        parts.append(f"Interested in studying in {', '.join(student.preferred_countries)}.")
    if student.english_test is not None:
        parts.append(
            f"Has a {student.english_test.test_type.upper()} score of {student.english_test.score}."
        )
    if student.nationality:
        parts.append(f"Nationality: {student.nationality}.")
    if student.current_residence_country:
        parts.append(f"Currently resides in {student.current_residence_country}.")
    return " ".join(parts)


# A search makes about 18 Pinecone queries that only wait on the network. In the
# default pool (CPU count + 4 threads, shared with OCR and the rest) searches
# queued behind each other and timed out under load (docs/MEASURE.md).
PINECONE_QUERY_THREADS = 64
_query_threads = ThreadPoolExecutor(
    max_workers=PINECONE_QUERY_THREADS, thread_name_prefix="pinecone"
)


async def in_query_thread(query_fn: Callable[..., Any], *args: Any) -> Any:
    return await asyncio.get_running_loop().run_in_executor(_query_threads, query_fn, *args)


@lru_cache(maxsize=8)
def _get_index(api_key: str, index_name: str):
    """One Pinecone client + Index handle per (key, index), built on first use.
    Index() looks up the index host over the network, so doing it per query was
    the main cost of a search. Holds no student data."""
    return Pinecone(api_key=api_key).Index(index_name)


# Small in-process memo of query embeddings (~10s each when it misses). The same
# student text is embedded again later in one search on the thin/no_match paths
# (near-miss advice), and again on a repeat search; the cache hands the first
# result back instead of calling Gemini a second time. Process-local only, never
# written anywhere; bounded so it can't grow without limit. The query text is
# built by _query_text above and carries no name, email or phone.
_EMBED_QUERY_CACHE_MAX = 256
_embed_query_cache: OrderedDict[tuple[str, str], list[float]] = OrderedDict()


async def _embed_query(settings: Settings, text_: str) -> list[float]:
    cache_key = (settings.gemini_embed_model, text_)
    cached = _embed_query_cache.get(cache_key)
    if cached is not None:
        _embed_query_cache.move_to_end(cache_key)
        return list(cached)
    embedder = await asyncio.to_thread(get_shared_embedder, settings)
    embeddings = await embedder.embed_batch([text_], task_type=EMBED_TASK_QUERY)
    embedding = embeddings[0]
    _embed_query_cache[cache_key] = list(embedding)  # only a successful embed is stored
    if len(_embed_query_cache) > _EMBED_QUERY_CACHE_MAX:
        _embed_query_cache.popitem(last=False)
    return embedding


def _query_alumni_candidates_sync(
    settings: Settings, query_embedding: list[float], candidate_ids: list[str]
):
    index = _get_index(settings.pinecone_api_key, settings.pinecone_alumni_index)
    result = index.query(
        vector=query_embedding,
        filter={"alumni_id": {"$in": candidate_ids}},
        top_k=ALUMNI_TOP_K,
        include_metadata=True,
    )
    return result.matches


def _query_approved_recommendations_sync(
    settings: Settings, query_embedding: list[float], candidate_ids: list[str]
):
    index = _get_index(settings.pinecone_api_key, settings.pinecone_approved_corpus_index)
    result = index.query(
        vector=query_embedding,
        filter={"corpus_id": {"$in": candidate_ids}},
        top_k=APPROVED_RECOMMENDATION_TOP_K,
        include_metadata=True,
    )
    return result.matches


def _query_universities_raw_sync(
    settings: Settings, query_embedding: list[float], university_ids: list[str]
):
    index = _get_index(settings.pinecone_api_key, settings.pinecone_university_index)
    result = index.query(
        vector=query_embedding,
        filter={"master_university_id": {"$in": university_ids}},
        top_k=UNIVERSITY_RAW_QUERY_TOP_K,
        include_metadata=True,
    )
    return result.matches


def _query_one_universitys_chunks_sync(
    settings: Settings, query_embedding: list[float], master_university_id: str
):
    index = _get_index(settings.pinecone_api_key, settings.pinecone_university_index)
    result = index.query(
        vector=query_embedding,
        filter={"master_university_id": {"$eq": master_university_id}},
        top_k=PER_CANDIDATE_RERANK_POOL_TOP_K,
        include_metadata=True,
    )
    return result.matches


def _desired_program_text(student: StudentProfilePayload) -> str:
    """What the student is actually asking for, program-wise -- compared
    against each chunk's detected_program_tags below. desired_course is
    optional (e.g. a student who only names a degree level); when it's
    missing, fall back to previous_major (required, never blank) as the
    next-best subject-matter signal -- a student who declines to name a
    specific course is still usually continuing in a related field, and
    without this fallback the comparison text degrades to just the degree
    level (e.g. "MSc"), which carries no subject at all and lets generic,
    non-subject-specific chunks win the re-rank over genuinely relevant
    ones (confirmed real case: a CS-background student with no named
    course got zero Computer Science grounding content for any candidate
    university). desired_degree_level alone (course and major both absent,
    which Pydantic's required previous_major field should make impossible
    in practice) still matches a bare degree-level-tagged chunk."""
    subject = student.desired_course or student.previous_major or ""
    return f"{student.desired_degree_level} {subject}".strip()


def _rerank_grounding_chunks(
    matches, chunks_by_id: dict[int, ChunkContent], desired_program_text: str
) -> list[ChunkContent]:
    """Sprint 8 Part B: fuzzy program-match re-rank, NOT a hard Pinecone
    metadata filter (real-investigated: Pinecone filters are exact-match
    only, and detected_program_tags is free-text LLM output with no
    controlled vocabulary, so a hard filter would silently drop real
    matches whenever tag phrasing varies -- see docs/roadmap.md Sprint 8
    Part B). A chunk with NO tags (general/university-wide content) is
    never penalized -- untagged is the normal, common case, not a
    mismatch. A chunk whose best-matching tag scores below
    PROGRAM_TAG_MISMATCH_THRESHOLD against the student's desired program
    gets its vector score softly down-weighted (never dropped outright),
    then the pool is re-sorted and truncated to PER_CANDIDATE_CHUNK_TOP_K --
    the same final count as before Part B, so reasoning-call token cost is
    unaffected by widening the raw retrieval pool above.

    Returns ChunkContent in final grounding order (dedup/missing-id-safe:
    chunks_by_id may have fewer entries than matches if a chunk_id was
    deleted between the Pinecone query and this Postgres lookup -- the same
    per-record isolation already used elsewhere in this module)."""
    scored: list[tuple[float, ChunkContent]] = []
    for match in matches:
        chunk = chunks_by_id.get(int(match.id))
        if chunk is None:
            continue
        score = match.score
        if chunk.detected_program_tags and desired_program_text:
            best_ratio = max(
                fuzz.token_set_ratio(desired_program_text, tag)
                for tag in chunk.detected_program_tags
            )
            if best_ratio < PROGRAM_TAG_MISMATCH_THRESHOLD:
                score *= PROGRAM_TAG_MISMATCH_PENALTY
        scored.append((score, chunk))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [chunk for _score, chunk in scored[:PER_CANDIDATE_CHUNK_TOP_K]]


# Topic-targeted grounding (2026-10). The main query above ranks a university's
# chunks by how much they resemble the STUDENT'S PROFILE, which reliably
# surfaces course, entry-requirement and fee pages -- and leaves intake dates
# and career/post-study-work content (different pages that rarely resemble a
# student profile) out of the top 15, so the report never mentioned them
# even when the scraped data had them. Each topic below is its own small
# query against the same university, so those pages get a seat regardless.
# Topic embeddings are constants, embedded once per process.
TOPIC_QUERIES: dict[str, str] = {
    "intake": (
        "When do the courses start? Available intakes and start dates, "
        "such as September or January."
    ),
    "career": (
        "Career prospects, graduate outcomes and post-study work opportunities "
        "after completing the course."
    ),
}
TOPIC_CHUNKS_PER_TOPIC = 2
_topic_embedding_cache: dict[tuple[str, str], list[float]] = {}


async def _topic_embedding(settings: Settings, topic: str) -> list[float]:
    cache_key = (settings.gemini_embed_model, topic)
    cached = _topic_embedding_cache.get(cache_key)
    if cached is None:
        cached = await _embed_query(settings, TOPIC_QUERIES[topic])
        _topic_embedding_cache[cache_key] = cached
    return cached


async def warm_topic_embeddings(settings: Settings) -> None:
    """Fill _topic_embedding_cache before many per-university fetches start at
    once. The cache is empty on a process's first search, so N concurrent
    _topic_matches calls would each embed the same topic queries at the same
    time (measured: 113s vs ~40s when run one after another). Never raises --
    _topic_matches already degrades to main-chunks-only on its own."""
    try:
        await asyncio.gather(*(_topic_embedding(settings, t) for t in TOPIC_QUERIES))
    except Exception as exc:
        logger.warning("topic embedding warm-up failed (%s: %s)", type(exc).__name__, exc)


async def warm_matching(settings: Settings) -> None:
    """Server-start warm-up: build the three Pinecone index handles, the ranking LLM
    client (about 12 s), the Gemini embedder and the topic embeddings the first
    search would otherwise build while a student waits.
    Never raises; a failed step is simply built on first use as before."""
    if not settings.pinecone_api_key:
        return
    names = (
        settings.pinecone_alumni_index,
        settings.pinecone_approved_corpus_index,
        settings.pinecone_university_index,
    )
    # The Gemini embedder (one client per key, 14-17 s) and the LLM client are built in
    # worker threads: built on the event loop they would freeze every request.
    results = await asyncio.gather(
        *(asyncio.to_thread(_get_index, settings.pinecone_api_key, n) for n in names),
        asyncio.to_thread(get_shared_structured_llm, settings),
        asyncio.to_thread(get_shared_embedder, settings),
        return_exceptions=True,
    )
    topic_results = await asyncio.gather(warm_topic_embeddings(settings), return_exceptions=True)
    for result in [*results, *topic_results]:
        if isinstance(result, Exception):
            logger.warning("matching warm-up step failed (%s: %s)", type(result).__name__, result)


def _query_topic_chunks_sync(
    settings: Settings, query_embedding: list[float], master_university_id: str
):
    index = _get_index(settings.pinecone_api_key, settings.pinecone_university_index)
    result = index.query(
        vector=query_embedding,
        filter={"master_university_id": {"$eq": master_university_id}},
        top_k=TOPIC_CHUNKS_PER_TOPIC,
        include_metadata=True,
    )
    return result.matches


async def _topic_matches(settings: Settings, master_university_id: str) -> list[list]:
    """One list of Pinecone matches per topic, in TOPIC_QUERIES order. Never
    raises: a topic lookup that fails just contributes nothing, it must never
    cost the student the recommendation the main chunks already support."""
    try:
        embeddings = await asyncio.gather(*(_topic_embedding(settings, t) for t in TOPIC_QUERIES))
        return list(
            await asyncio.gather(
                *(
                    in_query_thread(
                        _query_topic_chunks_sync, settings, embedding, master_university_id
                    )
                    for embedding in embeddings
                )
            )
        )
    except Exception as exc:
        logger.warning(
            "topic chunk lookup failed for %s (%s: %s) -- continuing with the main chunks only",
            master_university_id,
            type(exc).__name__,
            exc,
        )
        return []


def _is_other_program(chunk: ChunkContent, desired_program_text: str) -> bool:
    """True when the chunk is tagged for a program that clearly isn't the one
    the student wants (same comparison _rerank_grounding_chunks softly
    penalizes); an untagged chunk is general content and never "other"."""
    if not chunk.detected_program_tags or not desired_program_text:
        return False
    best_ratio = max(
        fuzz.token_set_ratio(desired_program_text, tag) for tag in chunk.detected_program_tags
    )
    return best_ratio < PROGRAM_TAG_MISMATCH_THRESHOLD


def _topic_grounding_chunks(
    topic_matches: list[list],
    chunks_by_id: dict[int, ChunkContent],
    already_used: set[int],
    desired_program_text: str,
) -> list[ChunkContent]:
    """The extra intake/career chunks to append after the main grounding
    chunks: in topic order then score order, skipping a chunk already present,
    one that no longer exists, and one clearly about a different program."""
    extra: list[ChunkContent] = []
    seen = set(already_used)
    for matches in topic_matches:
        for match in matches:
            chunk = chunks_by_id.get(int(match.id))
            if chunk is None or chunk.chunk_id in seen:
                continue
            if _is_other_program(chunk, desired_program_text):
                continue
            extra.append(chunk)
            seen.add(chunk.chunk_id)
    return extra


async def _fetch_grounding_chunks(
    engine: AsyncEngine,
    settings: Settings,
    query_embedding: list[float],
    master_university_id: str,
    student: StudentProfilePayload,
) -> list[str]:
    """Real course/intake/subject detail only ever exists in raw scraped
    text, never structured metadata (available_courses/available_degrees is
    a known, separate Phase 2 gap, out of scope here) -- this is how that
    detail reaches the reasoning call, grounded in real content per the
    locked grounding rule. Chunk ids come from each match's OWN `.id` field,
    never from match.metadata -- real-verified via a live index.fetch():
    the university index's metadata is exactly {data_type,
    master_university_id, source_type, source_url, status}, chunk_id is
    never a metadata key.

    Sprint 8 Part B: pulls a wider raw pool (PER_CANDIDATE_RERANK_POOL_TOP_K)
    than the final grounding count, then _rerank_grounding_chunks applies the
    fuzzy program-match adjustment and truncates back down to
    PER_CANDIDATE_CHUNK_TOP_K. This runs inside _compute_path_and_candidates'
    call tree (via _build_alumni_candidates/_build_fallback_candidates), so
    Part A's cache stores the already-reranked chunk order -- a cache hit
    never re-runs this fuzzy comparison.

    2026-10: the topic queries (TOPIC_QUERIES) run concurrently with the main
    query and their chunks are appended after the main PER_CANDIDATE_CHUNK_TOP_K
    ones, so a university's intake dates and career/post-study-work content
    reach the reasoning call too (at most TOPIC_CHUNKS_PER_TOPIC per topic)."""
    main_matches, topic_matches = await asyncio.gather(
        in_query_thread(
            _query_one_universitys_chunks_sync, settings, query_embedding, master_university_id
        ),
        _topic_matches(settings, master_university_id),
    )
    chunk_ids = {int(match.id) for match in main_matches}
    chunk_ids |= {int(match.id) for matches in topic_matches for match in matches}
    chunks = await get_chunks_by_ids(engine, list(chunk_ids))
    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    desired = _desired_program_text(student)
    reranked = _rerank_grounding_chunks(main_matches, chunks_by_id, desired)
    extra = _topic_grounding_chunks(
        topic_matches, chunks_by_id, {c.chunk_id for c in reranked}, desired
    )
    return [c.raw_chunked_data for c in reranked + extra]
