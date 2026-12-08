"""Sprint 7 matching engine (docs/roadmap.md) -- Stage 2 of the widget's
matching pipeline. Stage 1 (widget.py's classify_profile) only classifies;
this module does the actual search: a combined hard filter, alumni-
precedent search (up to 3 matches), university-wide fallback (up to 5
matches), and honest zero-match handling. See matching_ranking.py for the
final AI reasoning call this hands its results to, and matching_advisor.py
for the near-miss advisor call.

This is the first .query()/vector-search code anywhere in this system
(confirmed before writing this: every other Pinecone call in this codebase
is upsert/fetch/update/delete only) and the first multi-predicate WHERE
filter against alumni_profiles (every existing statement there is a
single-row lookup by alumni_id). Both Pinecone indexes are real-confirmed
cosine/1024-dim (matches multilingual-e5-large) -- score >= threshold is
the correct comparison direction for both.

Deliberately backend-only per the roadmap -- no widget-visible UI yet, this
ships as an API endpoint (app/api/routes/matching.py) a frontend can call
once built.

This is the orchestration layer only -- the hard-filter SQL
(matching_filters.py), Pinecone queries/embedding/re-rank
(matching_retrieval.py), near-miss gap math (matching_near_miss.py), and the
real alumni-vs-student closeness check (matching_closeness.py) each live in
their own module; this file sequences them (alumni -> approved -> fallback
tiers, caching, result assembly) and owns the one shared MatchResult shape.
"""

import asyncio
import logging
from typing import Literal

from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import search_cache
from app.services.llm import get_shared_structured_llm
from app.services.matching_advisor import generate_improvement_advice
from app.services.matching_closeness import (
    _alumni_meets_threshold,
    _prior_recommendation_meets_threshold,
)
from app.services.matching_constants import (
    ALUMNI_TOP_K,
    APPROVED_RECOMMENDATION_TOP_K,
    NO_MATCH_MESSAGE,
    THIN_RESULT_CANDIDATE_COUNT,
    UNIVERSITY_MAX_CANDIDATES,
)
from app.services.matching_content_fetch import get_alumni_story
from app.services.matching_filters import (
    _hard_filter_alumni_candidates,
    _hard_filter_approved_recommendations,
    _hard_filter_universities,
)
from app.services.matching_near_miss import _find_near_miss_universities
from app.services.matching_ranking import (
    CandidateInput,
    MatchReasoningError,
    RankedCandidate,
    rank_candidates,
)
from app.services.matching_retrieval import (
    _embed_query,
    _fetch_grounding_chunks,
    _query_alumni_candidates_sync,
    _query_approved_recommendations_sync,
    _query_text,
    _query_universities_raw_sync,
    in_query_thread,
    warm_topic_embeddings,
)
from app.services.widget import StudentProfilePayload

logger = logging.getLogger(__name__)


class MatchResult(BaseModel):
    path: Literal[
        "alumni_precedent", "approved_prior_suggestion", "university_fallback", "no_match"
    ] = Field(
        description=(
            '"alumni_precedent" means at least one candidate in '
            "ranked_candidates is alumni-backed -- NOT that every candidate "
            "is. A mixed result (1-2 real alumni matches topped up with "
            "university-only candidates to reach the cap of 3) still "
            'reports "alumni_precedent" here. "approved_prior_suggestion" '
            "(docs/roadmap.md §9.15) is the same kind of mixed-result "
            "reporting one tier down: it fires only when zero real alumni "
            "candidates exist, at least one real approved-recommendation "
            "precedent was found, and is reported even when THAT result is "
            "itself topped up with university-only candidates to reach the "
            "cap of 3. Per-candidate RankedCandidate.alumni_id (already "
            "nullable) is the source of truth for which specific candidates "
            "are story-backed vs. university-only -- approved-recommendation-"
            "backed candidates are NOT alumni-backed (alumni_id stays None "
            "for them too), since they carry no real alumnus outcome, just "
            "a counsellor-vetted precedent."
        )
    )
    ranked_candidates: list[RankedCandidate] = Field(default_factory=list)
    reasoning_error: str | None = None
    message: str | None = None
    opening_message: str | None = Field(
        default=None,
        description=(
            "Whole-response opening (2026-07-31 response-structure split): "
            "addresses the student once, reflects their real profile as a "
            "whole -- never per-candidate content, never duplicated in any "
            "ranked_candidates[].justification. Populated from the same "
            "single reasoning call as ranked_candidates (never a second "
            "LLM call). For a true no_match with real near-miss advice, "
            "this comes from generate_improvement_advice's own opening "
            "instead. None when reasoning_error is set (the call failed "
            "entirely) or there's nothing to say (empty no_match)."
        ),
    )
    closing_advice: str | None = Field(
        default=None,
        description=(
            "Whole-response closing (2026-07-31 response-structure split): "
            "general next-step guidance once, never per-candidate content. "
            "Same sourcing rules as opening_message."
        ),
    )
    improvement_advice: str | None = Field(
        default=None,
        description=(
            "Additive field (2026-07-31): real, honest advice on the "
            "closest real near-miss universities and what specific, real "
            "gap stands between the student and each -- populated for a "
            "true no_match, AND for a real but THIN result (see "
            "THIN_RESULT_CANDIDATE_COUNT -- e.g. a single real ranked "
            "candidate), so a lone match doesn't silently read as a "
            "complete result. Populated only when _find_near_miss_universities "
            "found at least one real, computable gap among universities NOT "
            "already present in ranked_candidates. None whenever the result "
            "isn't thin, nothing genuinely close exists, or the advice LLM "
            "call itself fails -- never force-generated."
        ),
    )
    data_quality_note: str | None = Field(
        default=None,
        description=(
            "Complementary to widget.py's regex-based _looks_like_gibberish "
            "check (roadmap.md §9.17): that check runs BEFORE this call ever "
            "happens and catches the clearest cases (e.g. zero-vowel "
            "keyboard-mash); this field is the reasoning call's own judgment "
            "on subtler cases the regex can't reliably catch (a mix of "
            "vowels and consonants that still isn't a real word). Sourced "
            "from the SAME single reasoning call as ranked_candidates, never "
            "a second LLM call. None in the normal case -- see "
            "RankingResult.data_quality_note's own docstring for the exact "
            "grounding rule (student's OWN input text only, never a "
            "judgment about weak-but-real answers)."
        ),
    )
    # Shallow/deep depth split (2026-10, replacing the OTP-unlock gate that
    # used to live here -- see select_depth below). search()'s own
    # computation and return value are UNCHANGED by this: every value
    # search() produces always carries BOTH depths (opening_message/
    # opening_message_shallow, closing_advice/closing_advice_shallow, and
    # each RankedCandidate's justification/justification_shallow) --
    # picking which one an HTTP response actually shows is a route-layer
    # concern (select_depth), never something search() itself decides.
    # None exactly when the matching deep field is also None (reasoning
    # failure, or the true no_match/thin-result advisor path, which never
    # populates a shallow variant at all -- see _finalize_no_match/
    # _thin_result_advice; select_depth falls back to the deep value for
    # those, since there's no per-candidate reasoning to shorten there and
    # near-miss advice is exactly as useful to a public viewer as anyone
    # else).
    opening_message_shallow: str | None = Field(
        default=None,
        description="Shorter sibling of opening_message -- see select_depth.",
    )
    closing_advice_shallow: str | None = Field(
        default=None,
        description="Shorter sibling of closing_advice -- see select_depth.",
    )


def select_depth(result: "MatchResult", depth: Literal["shallow", "deep"]) -> "MatchResult":
    """Pure, route-layer depth selection -- the direct replacement for
    otp.redact_for_lock's role, but never hiding/dropping any candidate
    (the product decision this replaces OTP with: show every real
    candidate always, just at a shallower reasoning depth for a caller
    that hasn't earned/requested full depth yet).

    depth="shallow": each RankedCandidate.justification becomes its own
    justification_shallow (falling back to the existing deep text if, for
    some reason, the shallow one is blank -- e.g. the omitted-candidate-
    index defensive branch in matching_ranking.py, which sets both to the
    same empty string anyway), same for opening_message/closing_advice at
    the MatchResult level. The `_shallow` sibling fields are nulled out of
    the returned copy -- the wire payload a public response actually sends
    carries one depth, not both.

    depth="deep": returns an equivalent copy with the top-level fields
    already at full depth (unchanged) and the `_shallow` siblings nulled
    out too, for the same reason -- a caller that picked a depth has no
    use for the other one once picked.
    """
    shallow_candidates = [
        c.model_copy(
            update={
                "justification": c.justification_shallow or c.justification,
                "justification_shallow": "",
            }
        )
        for c in result.ranked_candidates
    ]
    if depth == "shallow":
        return result.model_copy(
            update={
                "ranked_candidates": shallow_candidates,
                "opening_message": result.opening_message_shallow or result.opening_message,
                "closing_advice": result.closing_advice_shallow or result.closing_advice,
                "opening_message_shallow": None,
                "closing_advice_shallow": None,
            }
        )
    deep_candidates = [
        c.model_copy(update={"justification_shallow": ""}) for c in result.ranked_candidates
    ]
    return result.model_copy(
        update={
            "ranked_candidates": deep_candidates,
            "opening_message_shallow": None,
            "closing_advice_shallow": None,
        }
    )


# ── orchestration ──


class _TierPrefetch:
    """Pinecone tier queries started together up front. A result is only handed
    back to a caller that asks with the exact same inputs it was started with,
    so results are identical to running the queries one after another; an
    unused one is simply dropped."""

    def __init__(self) -> None:
        self._tasks: dict[tuple[str, tuple[str, ...]], asyncio.Future] = {}

    def start(self, kind: str, query_fn, settings: Settings, vector: list[float], ids: list[str]):
        task = asyncio.ensure_future(in_query_thread(query_fn, settings, vector, ids))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        self._tasks[(kind, tuple(ids))] = task

    async def run(
        self,
        kind: str,
        query_fn,
        settings: Settings,
        vector: list[float],
        ids: list[str],
    ):
        task = self._tasks.pop((kind, tuple(ids)), None)
        if task is not None:
            return await task
        return await in_query_thread(query_fn, settings, vector, ids)


async def _start_tier_prefetch(
    engine: AsyncEngine,
    settings: Settings,
    student: StudentProfilePayload,
    query_embedding: list[float],
) -> _TierPrefetch:
    """Called only once zero alumni candidates are confirmed, when the approved
    tier is always tried next. Starts the approved-recommendation and university
    queries together, each with the inputs the no-exclusions path would use, so
    the university query no longer waits for the approved one. Any step that
    fails here is just skipped; the real call site then runs it as before."""
    prefetch = _TierPrefetch()
    try:
        approved_map, universities = await asyncio.gather(
            _hard_filter_approved_recommendations(engine, student),
            _hard_filter_universities(engine, student),
            return_exceptions=True,
        )
        if isinstance(approved_map, dict) and approved_map:
            prefetch.start(
                "approved",
                _query_approved_recommendations_sync,
                settings,
                query_embedding,
                list(approved_map.keys()),
            )
        if isinstance(universities, dict) and universities:
            prefetch.start(
                "universities",
                _query_universities_raw_sync,
                settings,
                query_embedding,
                list(universities.keys()),
            )
    except Exception as exc:
        logger.warning("tier prefetch skipped (%s: %s)", type(exc).__name__, exc)
    return prefetch


async def _run_tier_query(
    prefetch: _TierPrefetch | None,
    kind: str,
    query_fn,
    settings: Settings,
    vector: list[float],
    ids: list[str],
):
    if prefetch is None:
        return await in_query_thread(query_fn, settings, vector, ids)
    return await prefetch.run(kind, query_fn, settings, vector, ids)


async def _fetch_chunks_concurrently(
    engine: AsyncEngine,
    settings: Settings,
    query_embedding: list[float],
    university_ids: list[str],
    student: StudentProfilePayload,
) -> list[list[str]]:
    """Grounding chunks for several universities at once, in input order.
    Warms the shared topic-embedding cache first so the concurrent fetches
    don't each re-embed the same topic queries on a process's first search.
    Does nothing for an empty list."""
    if not university_ids:
        return []
    await warm_topic_embeddings(settings)
    return list(
        await asyncio.gather(
            *(
                _fetch_grounding_chunks(engine, settings, query_embedding, uid, student)
                for uid in university_ids
            )
        )
    )


async def _search_universities(
    engine: AsyncEngine,
    settings: Settings,
    student: StudentProfilePayload,
    query_embedding: list[float],
    *,
    exclude_university_ids: set[str],
    cap: int,
    prefetch: _TierPrefetch | None = None,
) -> tuple[list[tuple[str, float, bool]], dict[str, tuple[str, str | None, bool | None]]]:
    """Hard-filter -> vector search -> dedupe-by-best-score-per-university ->
    ALWAYS fill to `cap` (2026-07-31 Part A). Shared by the pure
    university_fallback path (exclude_university_ids=set(),
    cap=UNIVERSITY_MAX_CANDIDATES) and the alumni-path top-up
    (exclude_university_ids={universities already used by an alumni
    match}, cap=remaining_slots).

    Real investigation, 2026-07-31: against the live 242-university
    dataset, every realistic profile tested scored ZERO universities at or
    above university_match_threshold=0.85 (real scores cluster at
    0.81-0.84) -- returning only threshold-clearing candidates meant
    `no_match` fired for essentially every real query. Fixed: take
    threshold-clearing candidates first (meets_threshold=True), then fill
    any remaining slots with the next-highest-scoring candidates
    REGARDLESS of threshold (meets_threshold=False) -- same real,
    already-scored pool, just not gated for this fill step. Only returns
    fewer than `cap` when the real distinct-university-scored count itself
    (see UNIVERSITY_RAW_QUERY_TOP_K's chunk-grained caveat) or the
    hard-filter-qualifying pool is genuinely smaller than `cap` -- never an
    arbitrary shortfall.

    The exclusion is applied to candidate_pool BEFORE _query_universities_raw_sync
    is ever called -- excluded ids are never part of the Pinecone `$in`
    filter, so an excluded (but high-scoring) university can never occupy
    one of the UNIVERSITY_RAW_QUERY_TOP_K raw slots in the first place.
    Filtering the *results* afterward instead would silently return fewer
    real candidates than actually available (a top-scoring-but-excluded
    university would waste a slot that a real, includable candidate could
    have used) -- this was deliberately checked, not assumed.

    Returns (top_universities, candidate_pool) -- top_universities is now
    (uid, score, meets_threshold) triples; candidate_pool is already
    exclusion-filtered, so it's safe to pass directly to
    _build_fallback_candidates as its name lookup. Empty top_universities
    now means ONLY one real thing: candidate_pool itself was empty (zero
    real hard-filter-qualifying universities) -- the sole remaining
    no_match trigger, per the real, near-impossible-given-242-universities
    edge case this represents."""
    qualifying_universities = await _hard_filter_universities(engine, student)
    candidate_pool = {
        uid: uni_data
        for uid, uni_data in qualifying_universities.items()
        if uid not in exclude_university_ids
    }
    top_universities: list[tuple[str, float, bool]] = []
    best_by_university: dict[str, float] = {}
    if candidate_pool:
        raw_matches = await _run_tier_query(
            prefetch,
            "universities",
            _query_universities_raw_sync,
            settings,
            query_embedding,
            list(candidate_pool.keys()),
        )
        for match in raw_matches:
            uid = match.metadata.get("master_university_id") if match.metadata else None
            if uid is None:
                continue
            if uid not in best_by_university or match.score > best_by_university[uid]:
                best_by_university[uid] = match.score
        ranked = sorted(best_by_university.items(), key=lambda kv: kv[1], reverse=True)
        cleared = [
            (uid, score) for uid, score in ranked if score >= settings.university_match_threshold
        ]
        below = [
            (uid, score) for uid, score in ranked if score < settings.university_match_threshold
        ]
        top_cleared = cleared[:cap]
        fill = below[: max(0, cap - len(top_cleared))]
        top_universities = [(uid, score, True) for uid, score in top_cleared] + [
            (uid, score, False) for uid, score in fill
        ]
        logger.info(
            "university fallback search: %d hard-filter-qualifying (%d after exclusions), "
            "%d raw Pinecone matches, %d distinct universities scored, %d cleared "
            "threshold=%.2f, %d filled below threshold to reach cap=%d (total returned: %d)",
            len(qualifying_universities),
            len(candidate_pool),
            len(raw_matches),
            len(best_by_university),
            len(cleared),
            settings.university_match_threshold,
            len(fill),
            cap,
            len(top_universities),
        )
    else:
        logger.info(
            "university fallback search: %d hard-filter-qualifying, 0 after exclusions -- "
            "no vector query run",
            len(qualifying_universities),
        )
    return top_universities, candidate_pool


async def _search_approved_recommendations(
    engine: AsyncEngine,
    settings: Settings,
    student: StudentProfilePayload,
    query_embedding: list[float],
    *,
    exclude_university_ids: set[str],
    cap: int,
    start_index: int = 0,
    prefetch: _TierPrefetch | None = None,
) -> tuple[list[CandidateInput], set[str]]:
    """3rd matching tier (docs/roadmap.md §9.15) -- hard-filter -> vector
    search -> dedupe-by-best-score-per-university -> cap, same real shape as
    _search_universities, restricted to real counsellor-approved precedent
    rows (approved_corpus.py) instead of the university-wide corpus.

    UNLIKE _search_universities' Part A "always fill to cap regardless of
    threshold" behavior: this tier only ever includes candidates that
    genuinely clear alumni_match_threshold (reused deliberately, not a new
    uncalibrated number -- this corpus is the same KIND of comparison as
    alumni_precedent, "does a similar prior student's profile really
    resemble this one," not the raw content-similarity comparison
    university_match_threshold calibrates for). A real shortfall here is
    expected and fine -- the caller falls through to university_fallback
    for whatever's still missing, exactly like the alumni tier's own
    top-up.

    Reuses the SAME query_embedding already computed for this search() call
    -- the corpus text (approved_corpus._build_embeddable_text) is built
    from the same _query_text phrasing the live query embedding uses, so
    they share a semantic space; no separate embed call needed.

    start_index (real bug fix, 2026-08-02): mirrors _build_fallback_candidates'
    own parameter EXACTLY, for the exact same reason -- this function's own
    `candidates` list independently starts numbering from 0, so when these
    candidates are appended after already-built alumni candidates (the
    mixed-fill top-up case in _compute_path_and_candidates), omitting this
    offset produces COLLIDING index values once concatenated. Real,
    confirmed bug: caught via a live HTTP round-trip showing a duplicated
    candidate and a missing one -- rank_candidates' `by_index` dict
    (matching_ranking.py) silently drops/overwrites whichever candidate
    shares an index with another. Defaults to 0, correct for this
    function's OTHER call site (the 0-real-alumni led-path), where nothing
    else has been built yet.

    Returns (candidates, qualifying_university_ids) -- the second element
    is every master_university_id that passed this tier's OWN hard filter
    (used for search_cache.py's invalidation index, same convention as
    _search_universities' candidate_pool), not just the ones that became
    real candidates."""
    candidate_map = await _hard_filter_approved_recommendations(engine, student)
    candidate_pool = {
        corpus_id: data
        for corpus_id, data in candidate_map.items()
        if data[0] not in exclude_university_ids
    }
    qualifying_university_ids = {data[0] for data in candidate_pool.values()}
    if not candidate_pool:
        logger.info(
            "approved-recommendation search: %d hard-filter-qualifying, 0 after exclusions -- "
            "no vector query run",
            len(candidate_map),
        )
        return [], qualifying_university_ids

    matches = await _run_tier_query(
        prefetch,
        "approved",
        _query_approved_recommendations_sync,
        settings,
        query_embedding,
        list(candidate_pool.keys()),
    )
    qualifying = [m for m in matches if m.score >= settings.alumni_match_threshold]
    logger.info(
        "approved-recommendation search: %d hard-filter-qualifying (%d after exclusions), "
        "%d Pinecone matches, %d cleared threshold=%.2f",
        len(candidate_map),
        len(candidate_pool),
        len(matches),
        len(qualifying),
        settings.alumni_match_threshold,
    )

    # Pick first (pure dedup + cap, no I/O), then fetch every picked
    # university's chunks concurrently -- same picks as the old fetch-in-loop.
    # qualifying is already Pinecone-score-descending (a plain top_k query,
    # never re-sorted) -- same "first match for a university is its real
    # best-scoring one" dedup discipline as _build_alumni_candidates.
    picked_ids: list[str] = []
    used_university_ids: set[str] = set()
    for match in qualifying:
        if len(picked_ids) >= cap:
            break
        master_university_id = candidate_pool[match.id][0]
        if master_university_id in used_university_ids:
            continue
        picked_ids.append(match.id)
        used_university_ids.add(master_university_id)
    all_chunks = await _fetch_chunks_concurrently(
        engine, settings, query_embedding, [candidate_pool[c][0] for c in picked_ids], student
    )

    candidates: list[CandidateInput] = []
    for corpus_id, chunks in zip(picked_ids, all_chunks, strict=True):
        (
            master_university_id,
            university_name,
            apply_url,
            scholarship_available,
            cgpa_percentage,
            _grade_descriptor,
            english_test_type,
            english_test_score,
        ) = candidate_pool[corpus_id]
        candidates.append(
            CandidateInput(
                index=start_index + len(candidates),
                alumni_id=None,  # never alumni-backed -- see MatchResult.path's own docstring
                master_university_id=master_university_id,
                university_name=university_name,
                apply_url=apply_url,
                scholarship_available=scholarship_available,
                meets_threshold=_prior_recommendation_meets_threshold(
                    student, cgpa_percentage, english_test_type, english_test_score
                ),
                story=None,  # a real precedent, not a fabricated narrative -- see
                # approved_corpus._build_embeddable_text's own docstring for why
                chunks=chunks,
                source="approved_corpus",
            )
        )
    return candidates, qualifying_university_ids


async def _compute_path_and_candidates(
    engine: AsyncEngine, settings: Settings, student: StudentProfilePayload
) -> tuple[
    Literal["alumni_precedent", "approved_prior_suggestion", "university_fallback", "no_match"],
    list[CandidateInput],
    set[str],
]:
    """The pre-reasoning computation search() caches (Sprint 8 Part A) --
    hard filter, alumni/university vector search, alumni-path top-up, the
    3rd-tier approved-recommendation path (docs/roadmap.md §9.15), and the
    pure fallback path. Split out from search() so a cache hit and a fresh
    compute can share the exact same downstream handling (_finalize, the
    no_match short-circuit).

    Alumni-led path tops up to ALUMNI_TOP_K total candidates when fewer
    than ALUMNI_TOP_K real alumni candidates are found (1 or 2, not 0 and
    not the full 3) -- the literal alumni -> approved -> fallback sequence
    applies to THIS top-up too, not just the 0-real-alumni case below: the
    approved-recommendation tier is tried first for the remaining slots,
    and university_fallback only fills whatever's still missing after
    that. A university already used by an alumni OR approved-corpus match
    is excluded from every later step in the chain.

    3rd tier (approved_prior_suggestion): reached in TWO places -- as a
    top-up inside the alumni-led branch above (1 or 2 real alumni already
    found), and as its own led-path below (0 real alumni). Both share the
    same real closeness-check/dedup logic (_search_approved_recommendations)
    and the same isolation discipline: wrapped in try/except, ANY failure
    (empty corpus, Pinecone error, embedding failure) falls straight
    through to the EXACT SAME university_fallback behavior this codebase
    had before this tier existed -- CRITICAL, real-verified isolation, not
    just claimed (see test_matching_approved_corpus.py's failure-injection
    tests, one per insertion point). This is also why the PURE fallback
    branch below (0 alumni, 0 approved-recommendation) is completely
    untouched by this change: reached in EXACTLY the same real circumstance
    as before this tier existed, same cap=UNIVERSITY_MAX_CANDIDATES=5 it
    always had -- never silently narrowed to 3 as a side effect.

    Returns (path, candidates, qualifying_university_ids) -- the third
    element is every master_university_id that was a hard-filter-qualifying
    candidate at ANY stage of this computation, not just the final
    candidate list (a no_match result would otherwise get zero invalidation-
    index entries at all -- see search_cache.py). Used only to build the
    cache's invalidation index; callers that don't cache can ignore it."""
    query_text = _query_text(student)
    query_embedding = await _embed_query(settings, query_text)

    candidate_map = await _hard_filter_alumni_candidates(engine, student)
    qualifying_university_ids = {uid for uid, *_rest in candidate_map.values()}
    alumni_matches = []
    if candidate_map:
        alumni_matches = await in_query_thread(
            _query_alumni_candidates_sync, settings, query_embedding, list(candidate_map.keys())
        )
    qualifying_alumni = [m for m in alumni_matches if m.score >= settings.alumni_match_threshold]
    logger.info(
        "alumni search: %d hard-filter-qualifying, %d Pinecone matches, %d cleared "
        "threshold=%.2f",
        len(candidate_map),
        len(alumni_matches),
        len(qualifying_alumni),
        settings.alumni_match_threshold,
    )

    alumni_candidates: list[CandidateInput] = []
    if qualifying_alumni:
        alumni_candidates = await _build_alumni_candidates(
            engine, settings, query_embedding, qualifying_alumni, candidate_map, student
        )

    if alumni_candidates:
        remaining_slots = ALUMNI_TOP_K - len(alumni_candidates)
        if remaining_slots > 0:
            used_university_ids = {c.master_university_id for c in alumni_candidates}

            # 3rd tier (docs/roadmap.md §9.15): try the approved-recommendation
            # corpus for these remaining slots BEFORE university_fallback --
            # the literal alumni -> approved -> fallback sequence applies
            # here too, not just the 0-real-alumni case below. Same
            # try/except isolation: any failure here must fall through to
            # the EXACT SAME university_fallback top-up this branch has
            # always had, never raise or change its cap/behavior.
            try:
                approved_topup, approved_university_ids = await _search_approved_recommendations(
                    engine,
                    settings,
                    student,
                    query_embedding,
                    exclude_university_ids=used_university_ids,
                    cap=remaining_slots,
                    start_index=len(alumni_candidates),
                )
                qualifying_university_ids |= approved_university_ids
            except Exception as exc:
                logger.warning(
                    "approved-recommendation top-up failed (%s: %s) -- falling through to the "
                    "existing university_fallback top-up, unaffected",
                    type(exc).__name__,
                    exc,
                )
                approved_topup = []

            if approved_topup:
                alumni_candidates.extend(approved_topup)
                used_university_ids |= {c.master_university_id for c in approved_topup}
                remaining_slots = ALUMNI_TOP_K - len(alumni_candidates)

            if remaining_slots > 0:
                top_universities, candidate_pool = await _search_universities(
                    engine,
                    settings,
                    student,
                    query_embedding,
                    exclude_university_ids=used_university_ids,
                    cap=remaining_slots,
                )
                qualifying_university_ids |= set(candidate_pool.keys())
                if top_universities:
                    topup = await _build_fallback_candidates(
                        engine,
                        settings,
                        query_embedding,
                        top_universities,
                        candidate_pool,
                        student,
                        start_index=len(alumni_candidates),
                    )
                    alumni_candidates.extend(topup)
        logger.info(
            "resolved path=alumni_precedent, %d total candidates (%d alumni-backed)",
            len(alumni_candidates),
            sum(1 for c in alumni_candidates if c.alumni_id is not None),
        )
        return "alumni_precedent", alumni_candidates, qualifying_university_ids

    # 0 qualifying alumni, OR every qualifying alumnus's story fetch failed
    # (_build_alumni_candidates returned []) -- either way, don't give up on
    # a real qualifying university pool over an unrelated alumni-side gap.
    # 3rd tier (docs/roadmap.md §9.15): try the approved-recommendation
    # corpus before falling all the way through to pure fallback. Isolated
    # in its own try/except -- ANY failure here (empty corpus, Pinecone
    # error, embedding failure) must fall through to the exact same
    # pre-existing pure-fallback behavior below, never raise or degrade it.
    approved_candidates: list[CandidateInput] = []
    prefetch = await _start_tier_prefetch(engine, settings, student, query_embedding)
    try:
        approved_candidates, approved_university_ids = await _search_approved_recommendations(
            engine,
            settings,
            student,
            query_embedding,
            exclude_university_ids=set(),
            cap=APPROVED_RECOMMENDATION_TOP_K,
            prefetch=prefetch,
        )
        qualifying_university_ids |= approved_university_ids
    except Exception as exc:
        logger.warning(
            "approved-recommendation tier failed (%s: %s) -- falling through to the existing "
            "university_fallback behavior, unaffected",
            type(exc).__name__,
            exc,
        )
        approved_candidates = []

    if approved_candidates:
        remaining_slots = APPROVED_RECOMMENDATION_TOP_K - len(approved_candidates)
        if remaining_slots > 0:
            used_university_ids = {c.master_university_id for c in approved_candidates}
            top_universities, candidate_pool = await _search_universities(
                engine,
                settings,
                student,
                query_embedding,
                exclude_university_ids=used_university_ids,
                cap=remaining_slots,
            )
            qualifying_university_ids |= set(candidate_pool.keys())
            if top_universities:
                topup = await _build_fallback_candidates(
                    engine,
                    settings,
                    query_embedding,
                    top_universities,
                    candidate_pool,
                    student,
                    start_index=len(approved_candidates),
                )
                approved_candidates.extend(topup)
        logger.info(
            "resolved path=approved_prior_suggestion, %d total candidates",
            len(approved_candidates),
        )
        return "approved_prior_suggestion", approved_candidates, qualifying_university_ids

    # approved-recommendation tier contributed nothing (empty, errored, or
    # nothing passed its own hard-filter/vector threshold) -- the ORIGINAL
    # pure fallback path, completely unchanged from before this tier existed,
    # same cap=UNIVERSITY_MAX_CANDIDATES=5 it always had.
    top_universities, candidate_pool = await _search_universities(
        engine,
        settings,
        student,
        query_embedding,
        exclude_university_ids=set(),
        cap=UNIVERSITY_MAX_CANDIDATES,
        prefetch=prefetch,
    )
    qualifying_university_ids |= set(candidate_pool.keys())
    if not top_universities:
        logger.info("resolved path=no_match, 0 candidates")
        return "no_match", [], qualifying_university_ids

    candidates = await _build_fallback_candidates(
        engine, settings, query_embedding, top_universities, candidate_pool, student, start_index=0
    )
    logger.info("resolved path=university_fallback, %d total candidates", len(candidates))
    return "university_fallback", candidates, qualifying_university_ids


async def search(
    engine: AsyncEngine, settings: Settings, redis: Redis, student: StudentProfilePayload
) -> MatchResult:
    """Entry point -- POST /matching/search calls this directly. Does NOT
    re-derive Stage 1's category matrix (widget.py's classify_profile) --
    the category rules already inform which student fields exist/matter,
    but this module consumes the raw StudentProfilePayload the same way
    Stage 1 does, not a re-run of Stage 1's own verdict.

    Alumni-led path tops up to ALUMNI_TOP_K total candidates from the
    university-wide pool when fewer than ALUMNI_TOP_K real alumni
    candidates are found (1 or 2, not 0 and not the full 3) -- a
    university already represented by an alumni match is excluded from
    the top-up search (see _search_universities). path still reports
    "alumni_precedent" for this mixed case (see MatchResult.path's field
    description) -- per-candidate RankedCandidate.alumni_id distinguishes
    which candidates are story-backed.

    Sprint 8 Part A: caches the pre-reasoning (path, candidates) result
    only (search_cache.py) -- the reasoning call below always runs fresh,
    on every request, regardless of cache status. Never caches LLM
    reasoning text."""
    student_json = student.model_dump_json(exclude=search_cache.FIELDS_NOT_IN_KEY)
    key = search_cache.cache_key(student_json)
    cached = await search_cache.get(redis, key)
    if cached is not None:
        path, candidates = cached
    else:
        path, candidates, qualifying_university_ids = await _compute_path_and_candidates(
            engine, settings, student
        )
        await search_cache.set(redis, key, path, candidates, qualifying_university_ids)

    if path == "no_match":
        return await _finalize_no_match(engine, settings, student)
    return await _finalize(engine, settings, student, path, candidates)


async def _finalize_no_match(
    engine: AsyncEngine, settings: Settings, student: StudentProfilePayload
) -> MatchResult:
    """Near-miss/improvement-advice is deliberately NOT part of the cached
    (path, candidates) pre-reasoning result -- same "reasoning-adjacent work
    always runs fresh" convention as _finalize's own ranking call. Recomputes
    a fresh query_embedding regardless of whether the no_match path itself
    was a cache hit -- a cheap, single embed call, and the alternative would
    require widening what search_cache.py stores for a rare (cache-hit AND
    no_match) combination."""
    query_embedding = await _embed_query(settings, _query_text(student))
    near_misses = await _find_near_miss_universities(
        engine, settings, student, query_embedding, exclude_university_ids=set()
    )
    if not near_misses:
        return MatchResult(path="no_match", message=NO_MATCH_MESSAGE)
    llm = await asyncio.to_thread(get_shared_structured_llm, settings)
    advisor_result = await generate_improvement_advice(llm, student, near_misses)
    if advisor_result is None:
        return MatchResult(path="no_match", message=NO_MATCH_MESSAGE)
    # 2026-07-31: this IS the whole narrative for a true no_match (no
    # ranked_candidates exist to carry their own opening/closing), so
    # opening_message/closing_advice come from the advisor call itself --
    # the only case where they're sourced outside rank_candidates.
    return MatchResult(
        path="no_match",
        message=NO_MATCH_MESSAGE,
        opening_message=advisor_result.opening_message,
        improvement_advice=advisor_result.advice,
        closing_advice=advisor_result.closing_advice,
    )


async def _build_alumni_candidates(
    engine: AsyncEngine,
    settings: Settings,
    query_embedding: list[float],
    qualifying_alumni: list,
    candidate_map: dict[
        str,
        tuple[
            str, str, str | None, bool | None, float | None, str | None, str | None, float | None
        ],
    ],
    student: StudentProfilePayload,
) -> list[CandidateInput]:
    """Real finding, 2026-07-31: 2+ real alumni can share the same real
    master_university_id (confirmed via a real query -- uni-9812a0febccb
    has exactly 2 today, the only university in the system that does).
    qualifying_alumni is already Pinecone-score-descending (a plain top_k
    query, never re-sorted), so the first match encountered for a given
    university is its real best-scoring one -- every later match for the
    SAME university is skipped here, not built into a second CandidateInput.

    Deliberately checked AFTER a successful story fetch, not before: if the
    best-scoring alumnus's story is missing (deleted between the hard
    filter and this fetch), the university isn't marked used yet, so a
    second, lower-scoring alumnus at the SAME real university can still
    stand in -- real resilience, not just dedup.

    Without this, the SAME real university could appear as two separate
    ranked_candidates entries (confirmed real bug: rendered as "1. test 2"
    and "2. test 2" in the widget, and as a real React duplicate-key
    console error in MatchResults.tsx, since master_university_id is the
    list key there). The freed-up slot flows into the existing top-up
    mechanism unchanged (_compute_path_and_candidates's
    remaining_slots = ALUMNI_TOP_K - len(alumni_candidates)), since
    top-up already excludes any university already used here."""
    # Three passes so the slow fetches can run concurrently without changing
    # which candidates are picked: (1) fetch every story at once, (2) pick
    # sequentially with the exact same dedup/skip rules as before, (3) fetch
    # the picked universities' chunks at once.
    stories = await asyncio.gather(*(get_alumni_story(engine, m.id) for m in qualifying_alumni))
    picked: list[tuple[str, str]] = []  # (alumni_id, story), in pick order
    used_university_ids: set[str] = set()
    for match, story in zip(qualifying_alumni, stories, strict=True):
        master_university_id = candidate_map[match.id][0]
        if master_university_id in used_university_ids:
            continue
        if story is None:
            # this alumni_id no longer exists (e.g. deleted between the hard
            # filter and this fetch) -- drop just this one candidate, never
            # fail the whole request over it (same per-record isolation as
            # the defensive CGPA/English-score exclusion above).
            continue
        picked.append((match.id, story))
        used_university_ids.add(master_university_id)
    all_chunks = await _fetch_chunks_concurrently(
        engine, settings, query_embedding, [candidate_map[a][0] for a, _story in picked], student
    )

    candidates: list[CandidateInput] = []
    for (alumni_id, story), chunks in zip(picked, all_chunks, strict=True):
        (
            master_university_id,
            university_name,
            apply_url,
            scholarship_available,
            alumni_cgpa,
            _alumni_grade_descriptor,
            alumni_english_test_type,
            alumni_english_test_score,
        ) = candidate_map[alumni_id]
        candidates.append(
            CandidateInput(
                index=len(candidates),
                alumni_id=alumni_id,
                master_university_id=master_university_id,
                university_name=university_name,
                apply_url=apply_url,
                scholarship_available=scholarship_available,
                # Fix 2 (2026-07-31): a real, computed closeness check --
                # clearing the semantic/vector similarity bar (above) never
                # meant the student's real CGPA/grade/English score was
                # anywhere close to this alumnus's; see
                # _alumni_meets_threshold's own docstring.
                meets_threshold=_alumni_meets_threshold(
                    student, alumni_cgpa, alumni_english_test_type, alumni_english_test_score
                ),
                story=story,
                chunks=chunks,
                source="alumni",
            )
        )
    return candidates


async def _build_fallback_candidates(
    engine: AsyncEngine,
    settings: Settings,
    query_embedding: list[float],
    top_universities: list[tuple[str, float, bool]],
    qualifying_universities: dict[str, tuple[str, str | None, bool | None]],
    student: StudentProfilePayload,
    *,
    start_index: int = 0,
) -> list[CandidateInput]:
    """start_index lets this continue an already-started index sequence --
    needed when these candidates are appended after alumni candidates built
    by _build_alumni_candidates (which independently starts its own list
    from 0); without an offset, both builders would produce colliding
    index=0 entries once concatenated, and rank_candidates' by_index
    lookup depends on indices being unique.

    top_universities' third element (meets_threshold, from
    _search_universities' Part A fill) threads straight onto each
    CandidateInput -- the reasoning call needs it to calibrate its tone
    per candidate (see REASONING_SYSTEM_PROMPT)."""
    # Every university's chunk fetch is independent of the others, so they run
    # concurrently (gather keeps input order) instead of one after another.
    all_chunks = await _fetch_chunks_concurrently(
        engine,
        settings,
        query_embedding,
        [uid for uid, _score, _meets in top_universities],
        student,
    )
    candidates: list[CandidateInput] = []
    for (master_university_id, _score, meets_threshold), chunks in zip(
        top_universities, all_chunks, strict=True
    ):
        university_name, apply_url, scholarship_available = qualifying_universities[
            master_university_id
        ]
        candidates.append(
            CandidateInput(
                index=start_index + len(candidates),
                alumni_id=None,
                master_university_id=master_university_id,
                university_name=university_name,
                apply_url=apply_url,
                scholarship_available=scholarship_available,
                meets_threshold=meets_threshold,
                story=None,
                chunks=chunks,
                source="fallback",
            )
        )
    return candidates


async def _thin_result_advice(
    engine: AsyncEngine,
    settings: Settings,
    llm,
    student: StudentProfilePayload,
    candidates: list[CandidateInput],
) -> str | None:
    """THIN_RESULT_CANDIDATE_COUNT extension of near-miss advisor mode: a
    real result this thin still deserves honest "here's what's close"
    guidance, not just a true no_match. Excludes every university already
    present in `candidates` so a near-miss never just re-suggests the same
    real match the student already got. Recomputes a fresh query_embedding
    (same "reasoning-adjacent work always runs fresh, cheap single embed
    call" convention as _finalize_no_match) -- deliberately not threaded
    through from _compute_path_and_candidates, since that would require
    widening it (and search_cache.py's cache) for what's normally a no-op
    path. None whenever the result isn't thin, or no real near-miss gap
    exists -- never force-generated."""
    if len(candidates) > THIN_RESULT_CANDIDATE_COUNT:
        return None
    exclude_university_ids = {c.master_university_id for c in candidates}
    query_embedding = await _embed_query(settings, _query_text(student))
    near_misses = await _find_near_miss_universities(
        engine, settings, student, query_embedding, exclude_university_ids=exclude_university_ids
    )
    if not near_misses:
        return None
    advisor_result = await generate_improvement_advice(llm, student, near_misses)
    if advisor_result is None:
        return None
    # only `.advice` -- the real match already has its own real
    # opening_message/closing_advice from rank_candidates; this is a
    # supplementary note, not a second whole-response narrative.
    return advisor_result.advice


async def _finalize(
    engine: AsyncEngine,
    settings: Settings,
    student: StudentProfilePayload,
    path: Literal["alumni_precedent", "approved_prior_suggestion", "university_fallback"],
    candidates: list[CandidateInput],
) -> MatchResult:
    if not candidates:
        # every qualifying alumni candidate's story fetch failed (or, for
        # the fallback path, this literally can't happen since it has no
        # per-candidate fetch that can fail before this point) -- the
        # honest zero-match case, not a partial/degraded result.
        return MatchResult(path="no_match", message=NO_MATCH_MESSAGE)
    llm = await asyncio.to_thread(get_shared_structured_llm, settings)
    try:
        ranking_result = await rank_candidates(llm, student, candidates)
    except MatchReasoningError as exc:
        # never lose the already-fetched candidate data over an LLM
        # failure -- same "never lose already-successful work" instinct as
        # generate_success_story/_run_and_persist_merge elsewhere in this
        # codebase. Returned unranked (original retrieval order), with the
        # failure surfaced explicitly rather than hidden. No
        # opening_message/closing_advice here -- the call that would have
        # produced them is exactly the one that failed.
        unranked = [
            RankedCandidate(
                alumni_id=c.alumni_id,
                master_university_id=c.master_university_id,
                university_name=c.university_name,
                apply_url=c.apply_url,
                scholarship_available=c.scholarship_available,
                meets_threshold=c.meets_threshold,
                source=c.source,
                rank=i + 1,
                justification="",
                justification_shallow="",
            )
            for i, c in enumerate(candidates)
        ]
        improvement_advice = await _thin_result_advice(engine, settings, llm, student, candidates)
        return MatchResult(
            path=path,
            ranked_candidates=unranked,
            reasoning_error=str(exc),
            improvement_advice=improvement_advice,
        )
    improvement_advice = await _thin_result_advice(engine, settings, llm, student, candidates)
    return MatchResult(
        path=path,
        ranked_candidates=ranking_result.ranked_candidates,
        opening_message=ranking_result.opening_message,
        opening_message_shallow=ranking_result.opening_message_shallow,
        closing_advice=ranking_result.closing_advice,
        closing_advice_shallow=ranking_result.closing_advice_shallow,
        improvement_advice=improvement_advice,
        data_quality_note=ranking_result.data_quality_note,
    )
