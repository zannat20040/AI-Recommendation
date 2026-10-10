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

Pinecone query calls still use a fresh client per call, dispatched via
asyncio.to_thread, matching every existing Pinecone call site's convention
exactly (none of them reuse app.state.clients.pinecone or cache an Index
handle)."""

import asyncio

from pinecone import Pinecone
from rapidfuzz import fuzz
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.gemini_embed import EMBED_TASK_QUERY, get_embedder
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


async def _embed_query(settings: Settings, text_: str) -> list[float]:
    embedder = get_embedder(settings)
    embeddings = await embedder.embed_batch([text_], task_type=EMBED_TASK_QUERY)
    return embeddings[0]


def _query_alumni_candidates_sync(
    settings: Settings, query_embedding: list[float], candidate_ids: list[str]
):
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_alumni_index)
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
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_approved_corpus_index)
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
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_university_index)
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
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_university_index)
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
    never re-runs this fuzzy comparison."""
    matches = await asyncio.to_thread(
        _query_one_universitys_chunks_sync, settings, query_embedding, master_university_id
    )
    chunk_ids = [int(match.id) for match in matches]
    chunks = await get_chunks_by_ids(engine, chunk_ids)
    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    reranked = _rerank_grounding_chunks(matches, chunks_by_id, _desired_program_text(student))
    return [c.raw_chunked_data for c in reranked]
