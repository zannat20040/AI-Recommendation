"""Sprint 7 matching engine (docs/roadmap.md) -- Stage 2 of the widget's
matching pipeline. Stage 1 (widget.py's classify_profile) only classifies;
this module does the actual search: a combined hard filter, alumni-
precedent search (up to 3 matches), university-wide fallback (up to 5
matches), and honest zero-match handling. See matching_reasoning.py for the
final AI reasoning call this hands its results to.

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
"""

import asyncio
import logging
from typing import Literal

from pinecone import Pinecone
from pydantic import BaseModel, Field
from rapidfuzz import fuzz
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import search_cache
from app.services.llm import get_structured_llm
from app.services.matching_reasoning import (
    CandidateInput,
    ChunkContent,
    MatchReasoningError,
    NearMissGap,
    NearMissUniversity,
    RankedCandidate,
    generate_improvement_advice,
    get_alumni_story,
    get_chunks_by_ids,
    rank_candidates,
)
from app.services.widget import StudentProfilePayload

# Pinecone returns the N highest-scoring vectors in a filtered set, so
# top_k=N alone already guarantees "every candidate that would clear the
# threshold, capped at N" -- nothing scoring higher than the Nth result
# could be excluded. See search()'s docstring for the one exception
# (university index is chunk-grained, not alumni-grained -- see below).
# Also doubles as the TOTAL candidate-slot target for the alumni-led path
# once fewer than this many real alumni candidates are found -- the
# remaining slots are topped up from the university-wide pool (see
# search()), so this is "the alumni Pinecone top_k" AND "the alumni-path's
# overall cap," not two separately-tunable numbers that happen to match.
ALUMNI_TOP_K = 3
# The university index has many vectors per university (chunk-grained, not
# one-per-university like the alumni index) -- a plain top_k=5 raw query
# could return 5 chunks from the SAME university, not 5 distinct
# universities. Query wider, deduplicate by university keeping each one's
# best-scoring chunk, THEN cap at this many distinct universities.
UNIVERSITY_RAW_QUERY_TOP_K = 30
UNIVERSITY_MAX_CANDIDATES = 5
# Near-miss advisor mode (no_match only): up to this many real universities
# with a computable, real gap -- not an arbitrary cap of 3, per the real
# scope decision behind this constant. Fewer are returned whenever fewer
# genuinely have a computable gap.
NEAR_MISS_MAX_CANDIDATES = 5
# Real, single-result-case extension (2026-07-31): a real result with only
# this many (or fewer) ranked candidates also gets near-miss advice
# alongside its real match(es), not just a true no_match -- a lone ranked
# candidate otherwise reads to the student like a complete, exhaustive
# result rather than the thin real pool it actually is. Deliberately just
# 1, not "anything under UNIVERSITY_MAX_CANDIDATES" -- 2-3 real ranked
# options is already a normal result, not the thin case this session
# confirmed (real data: single-alumni/single-university results with real
# fallback scores sitting under threshold for everything else).
THIN_RESULT_CANDIDATE_COUNT = 1
# Context-gathering for one specific (already-qualifying) university's
# content -- not itself a scored match, just grounding for the reasoning
# call, so a modest fixed size rather than a tunable threshold. Real-
# measured against the live university_chunks table: 532 real chunks,
# avg length 1619 chars (~405 tokens at ~4 chars/token), max 2003 (a
# chunking-size ceiling); the heaviest real university alone has 230
# chunks. top_k=5 was confirmed too narrow -- real fee/PTE/scholarship
# content was sometimes sitting outside the 5 nearest. 15 is a real,
# evidence-based widening (3x), still a small fraction of any university's
# real content (still genuinely vector-scored, not "fetch everything").
# Worst-case token cost: 5 fallback candidates x 15 chunks x ~405 tokens
# ~= 30K tokens of chunk content -- real-confirmed comfortably inside
# gemini-3.1-flash-lite's real documented 1,048,576-token context window
# (the alumni-led path never exceeds 3 candidates total, so its worst case
# is smaller still). This is the FINAL grounding-chunk count handed to the
# reasoning call and cached by search_cache.py -- Sprint 8 Part B's re-rank
# below widens the RAW retrieval pool (PER_CANDIDATE_RERANK_POOL_TOP_K) but
# always truncates back down to this many before a CandidateInput is built,
# so this worst-case token cost is deliberately unchanged by Part B.
PER_CANDIDATE_CHUNK_TOP_K = 15
# Sprint 8 Part B: the raw Pinecone pull backing the re-rank below (real
# leakage repro: a Brunel MBA-fee query surfaced unrelated Engineering/
# Health-Sciences chunks at raw ranks 6-7, inside the old top_k=15 -- with
# no re-rank step, those chunks would already be lost before ever reaching
# _rerank_grounding_chunks). Wider than PER_CANDIDATE_CHUNK_TOP_K so a
# genuinely relevant chunk sitting just past the old cutoff has room to be
# pulled back up by the fuzzy program-match boost/penalty before the final
# truncation to PER_CANDIDATE_CHUNK_TOP_K.
PER_CANDIDATE_RERANK_POOL_TOP_K = 30
# rapidfuzz token_set_ratio is 0-100. Below this, a chunk's best-matching
# detected_program_tags entry is considered a different program from what
# the student wants -- reasoned, not measured against real mismatched-tag
# data yet (see the Part B re-test); revisit if the real Brunel re-test
# shows this cutting too aggressively or too little.
PROGRAM_TAG_MISMATCH_THRESHOLD = 60
# A soft down-weight, not an exclusion -- LLM tag extraction is imperfect,
# so a mismatched tag lowers a chunk's effective rank rather than dropping
# it outright (a hard Pinecone metadata filter was considered and rejected
# for exactly this reason -- see docs/roadmap.md Sprint 8 Part B notes).
PROGRAM_TAG_MISMATCH_PENALTY = 0.5

# ── Fix 2 (2026-07-31): real student-vs-alumnus closeness check, replacing
# the previous unconditional meets_threshold=True for every alumni-backed
# candidate. Real, confirmed trust/safety gap: the vector-similarity score
# that gates alumni_precedent (ALUMNI_MATCH_THRESHOLD, above) is computed
# from _query_text()'s major/degree-level/country/nationality TEXT --
# CGPA/grade is never part of that text, so clearing the semantic bar has
# never meant "this student's real credentials resemble this alumnus's."
# These constants/functions are the real, additive check on top of that
# existing bar, never a replacement for it. ──

# No cgpa_scale is stored for alumni_cgpa (extracted verbatim from real
# documents on whatever scale the source document itself used -- see
# alumni_extraction.py's own docstring). Real distributional calibration
# (the same method used for university_match_threshold -- measuring a real
# score distribution across many real rows) isn't possible here: the real
# alumni corpus is only 2-3 rows deep, nowhere near enough to measure a
# real distribution against. This is a REASONED estimate instead: ~10
# percentage points is roughly one real grade-classification band in the
# systems this platform sees (e.g. UK Second-Upper vs Second-Lower is
# about a 10-point band; on a 4.0 scale, 10% of 100 is 0.4 GPA points --
# genuinely a different grade tier, not noise). Close enough that a real
# alumnus's precedent still honestly applies; far enough that a wildly
# weaker student can't borrow a stronger alumnus's confidence.
ALUMNI_CGPA_CLOSENESS_MARGIN_PCT = 10.0
# English test closeness margins, one per test type -- deliberately NOT a
# cross-test conversion (that's exactly what _ielts_gap/_pte_gap already
# refuse to do elsewhere in this module); each margin is reasoned
# independently against that test's OWN real reporting granularity/
# published concordance tables, never against another test's number:
# - IELTS: 0.5 -- the smallest real band IELTS itself reports; half a band
#   is the natural "still close" unit on this scale.
# - PTE: 5.0 points -- published IELTS<->PTE concordance tables place
#   roughly 10 PTE points per 1.0 IELTS band, so 5 PTE is approximately
#   the same half-band distance.
# - TOEFL: 6.0 points -- published concordance tables place roughly 10-12
#   TOEFL points per 1.0 IELTS band, so 6 is approximately the same
#   half-band distance.
ALUMNI_ENGLISH_CLOSENESS_MARGIN: dict[str, float] = {"ielts": 0.5, "pte": 5.0, "toefl": 6.0}

# 3rd matching tier (docs/roadmap.md §9.15, picked up now that real approved
# rows exist): same dual-purpose shape as ALUMNI_TOP_K -- both the Pinecone
# top_k for this tier's own query AND its total candidate-slot target,
# mirroring how the alumni-led path targets 3 total. Deliberately the SAME
# number as ALUMNI_TOP_K, not a separately-tunable one: this tier sits in
# the exact same "how many precedent-backed candidates before topping up
# with the generic pool" role the alumni tier already occupies.
APPROVED_RECOMMENDATION_TOP_K = ALUMNI_TOP_K

logger = logging.getLogger(__name__)

NO_MATCH_MESSAGE = (
    "No strong match was found among current alumni or university records for this profile."
)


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
    # Email-OTP unlock (Sprint 8/9.x, app/services/otp.py). search()'s own
    # computation and return value are COMPLETELY UNCHANGED by this field --
    # every value search() produces always has locked=False; the /matching/search
    # route is what constructs a SEPARATE, locked=True copy for an unverified
    # student's HTTP response only (see otp.redact_for_lock), never by mutating
    # the real result this function returns. False/None are also exactly what
    # every response persisted before this field existed effectively means
    # once read back (student_submissions.py's response_json parsing already
    # tolerates older/missing keys via .get(), same precedent as `source`).
    locked: bool = False
    locked_candidate_count: int | None = Field(
        default=None,
        description=(
            "Only set when locked=True: how many additional real candidates "
            "exist beyond the single one shown, so the widget can render "
            "'N more matches -- verify to unlock' without knowing anything "
            "about their content."
        ),
    )


# ── combined hard filter -- country/budget/CGPA/IELTS predicates are
# shared between the alumni-candidate query (joined through the alumni's
# admitting university) and the university-fallback query (queried
# directly); nationality/residence and the defensive value-range exclusion
# are alumni-row-specific, with no university-side equivalent. Built
# dynamically (mirrors universities.py's update_requirements() -- the only
# existing precedent for "iterate optional fields, build a predicate list"
# in this codebase) rather than one static query with a sentinel flag per
# optional dimension. Every actual VALUE still goes through a bound param;
# only which predicates to include is dynamic, so this is not string-
# interpolation-of-user-input. ──


def _fixed_constraint_predicates(
    student: StudentProfilePayload, alias: str
) -> tuple[list[str], dict[str, object]]:
    """Country/visa/budget -- real, non-improvable-by-the-student constraints
    (a country preference or a past visa rejection isn't something more
    study/test prep changes, and budget is a fixed limit, not a requirement
    to clear). Split out from the academic half below (Sprint 9.5 near-miss
    work) specifically so near-miss discovery can keep these as hard
    exclusions while relaxing ONLY the academic predicates into gap
    computations -- a near-miss university must still be a real, affordable,
    visa-clean option, just one the student doesn't yet academically clear."""
    predicates: list[str] = []
    params: dict[str, object] = {}

    if student.preferred_countries:
        predicates.append(
            f"LOWER(TRIM({alias}.country)) = ANY(CAST(:preferred_countries AS TEXT[]))"
        )
        params["preferred_countries"] = [c.lower().strip() for c in student.preferred_countries]

    if student.visa_rejection_history:
        predicates.append(
            f"({alias}.country IS NULL OR "
            f"LOWER(TRIM({alias}.country)) != ALL(CAST(:rejected_countries AS TEXT[])))"
        )
        params["rejected_countries"] = [c.lower().strip() for c in student.visa_rejection_history]

    if student.budget_annual_gbp is not None:
        predicates.append(
            f"({alias}.average_tuition_fee_annual_gbp IS NULL "
            f"OR {alias}.average_tuition_fee_annual_gbp <= :budget)"
        )
        params["budget"] = student.budget_annual_gbp

    return predicates, params


def _academic_requirement_predicates(
    student: StudentProfilePayload, alias: str
) -> tuple[list[str], dict[str, object]]:
    """CGPA/IELTS -- real, improvable-by-the-student academic bars (a near-
    miss university can fail these and still be worth showing, with the real
    gap surfaced, unlike the fixed constraints above)."""
    predicates: list[str] = []
    params: dict[str, object] = {}

    # CGPA: min_cgpa_required has no recorded scale (universities.py's own
    # _check_requirement_ranges comment: real values span 4.0/5.0/10.0/100-
    # point scales with nothing marking which). A value <=10 is ambiguous --
    # guessing which scale it's on risks silently wrong-filtering either
    # direction, so that case is treated as "unconfirmed, don't filter,"
    # the same NULL-semantics convention as everywhere else here, just
    # triggered by ambiguity instead of a literal NULL. Only a value >10
    # (unambiguously a percentage/100-point scale) is ever compared.
    if student.cgpa is not None:
        predicates.append(
            f"({alias}.min_cgpa_required IS NULL OR {alias}.min_cgpa_required <= 10 "
            "OR :student_cgpa_pct >= " + f"{alias}.min_cgpa_required)"
        )
        params["student_cgpa_pct"] = (student.cgpa / student.cgpa_scale) * 100

    # IELTS: only comparable when the student's own test IS ielts -- no
    # cross-test conversion table exists in this codebase (that's exactly
    # why min_ielts_equivalent_required is its own separate field, not a
    # PTE/TOEFL -> IELTS converter). Deliberate, same convention the
    # near-miss gap computation below reuses: never infer a cross-test
    # equivalence (IELTS-vs-PTE-required, or vice versa) -- if the
    # student's test type doesn't match the field being checked, that
    # dimension is simply not evaluated, not guessed at.
    if student.english_test is not None and student.english_test.test_type == "ielts":
        predicates.append(
            f"({alias}.min_ielts_required IS NULL "
            f"OR :student_ielts_score >= {alias}.min_ielts_required)"
        )
        params["student_ielts_score"] = student.english_test.score

    return predicates, params


def _university_requirement_predicates(
    student: StudentProfilePayload, alias: str
) -> tuple[list[str], dict[str, object]]:
    """Country/budget/CGPA/IELTS combined -- comparable against ANY
    university_metadata-aliased table, so this is reused for both the
    alumni-joined query and the direct fallback query. NULL semantics
    throughout match the existing codebase-wide convention (docs/schema.sql's
    own comment on these fields): NULL/unconfirmed means "don't filter on
    this dimension," never a real threshold of zero. Composed from
    _fixed_constraint_predicates + _academic_requirement_predicates -- see
    each for why they're split (near-miss discovery uses only the fixed
    half)."""
    fixed_predicates, fixed_params = _fixed_constraint_predicates(student, alias)
    academic_predicates, academic_params = _academic_requirement_predicates(student, alias)
    return fixed_predicates + academic_predicates, {**fixed_params, **academic_params}


def _alumni_row_predicates(student: StudentProfilePayload) -> tuple[list[str], dict[str, object]]:
    """Alumni-row-specific predicates: the defensive CGPA/English-score
    range exclusion (nothing gates these at write time today, unlike
    university requirement fields or the student's own profile -- Stage 1's
    check_minimum_threshold() already gates the student side before this
    module ever runs) and the nationality/residence confirmed-mismatch
    exclusion (both sides must be non-null AND differ to exclude -- either
    side NULL means "unknown, don't filter," matching the same convention
    as every other dimension here; most existing alumni rows predate this
    field, 2026-07-28, so a strict "require non-null match" would have
    excluded most of the pool by data-sparsity accident, not a real signal)."""
    predicates = [
        # required to scope this alumni's grounding-chunk search
        "ap.master_university_id IS NOT NULL",
        "(ap.alumni_cgpa IS NULL OR ap.alumni_cgpa BETWEEN 0 AND 100)",
        "(ap.alumni_english_test_score IS NULL OR ("
        "(ap.alumni_english_test_type = 'ielts' AND "
        "ap.alumni_english_test_score BETWEEN 0 AND 9) OR "
        "(ap.alumni_english_test_type = 'pte' AND "
        "ap.alumni_english_test_score BETWEEN 10 AND 90) OR "
        "(ap.alumni_english_test_type = 'toefl' AND "
        "ap.alumni_english_test_score BETWEEN 0 AND 120) OR "
        "ap.alumni_english_test_type = 'other'))",
    ]
    params: dict[str, object] = {}

    if student.nationality:
        predicates.append(
            "(ap.alumni_nationality IS NULL "
            "OR LOWER(TRIM(ap.alumni_nationality)) = :student_nationality)"
        )
        params["student_nationality"] = student.nationality.lower().strip()

    if student.current_residence_country:
        predicates.append(
            "(ap.alumni_current_residence_country IS NULL "
            "OR LOWER(TRIM(ap.alumni_current_residence_country)) = :student_residence)"
        )
        params["student_residence"] = student.current_residence_country.lower().strip()

    return predicates, params


async def _hard_filter_alumni_candidates(
    engine: AsyncEngine, student: StudentProfilePayload
) -> dict[
    str,
    tuple[str, str, str | None, bool | None, float | None, str | None, str | None, float | None],
]:
    """Returns {alumni_id: (master_university_id, university_name, apply_url,
    scholarship_available, alumni_cgpa, alumni_grade_descriptor,
    alumni_english_test_type, alumni_english_test_score)} for every
    candidate passing the combined filter and currently
    pinecone_status='synced' (an 'orphaned' row has no live vector to
    similarity-match against yet -- confirmed nothing existing checks this
    at read time). master_university_id/university_name/apply_url/
    scholarship_available are returned alongside the id (not just
    alumni_id) because the alumni Pinecone index's metadata holds ONLY
    alumni_id (CLAUDE.md) -- the admitting university has to come from here,
    there's nowhere else to get it once Pinecone returns a match. These cost
    nothing extra to read here -- university_metadata is already joined for
    the hard filter itself.

    Fix 2 (2026-07-31, real trust/safety refinement): alumni_cgpa/
    alumni_grade_descriptor/alumni_english_test_type/alumni_english_test_score
    are new here -- _build_alumni_candidates needs them to compute a REAL
    student-vs-alumnus closeness check (see _alumni_meets_threshold below)
    instead of the previous unconditional meets_threshold=True. Already
    real/valid by the time they reach here -- _alumni_row_predicates' own
    defensive BETWEEN 0 AND 100 (cgpa) / per-test-type range check (English
    score) already excludes a garbage value at the SQL level; only
    presence/closeness is decided in Python."""
    uni_predicates, uni_params = _university_requirement_predicates(student, alias="um")
    alumni_predicates, alumni_params = _alumni_row_predicates(student)
    predicates = ["ap.pinecone_status = 'synced'", *alumni_predicates, *uni_predicates]
    params = {**alumni_params, **uni_params}
    sql = text(f"""
        SELECT ap.alumni_id, ap.master_university_id, um.university_name, um.apply_url,
               um.scholarship_available, ap.alumni_cgpa, ap.alumni_grade_descriptor,
               ap.alumni_english_test_type, ap.alumni_english_test_score
        FROM alumni_profiles ap
        JOIN university_metadata um ON um.master_university_id = ap.master_university_id
        WHERE {" AND ".join(predicates)}
        """)
    async with engine.connect() as conn:
        rows = (await conn.execute(sql, params)).all()
    return {
        row.alumni_id: (
            row.master_university_id,
            row.university_name,
            row.apply_url,
            row.scholarship_available,
            row.alumni_cgpa,
            row.alumni_grade_descriptor,
            row.alumni_english_test_type,
            row.alumni_english_test_score,
        )
        for row in rows
    }


async def _hard_filter_universities(
    engine: AsyncEngine, student: StudentProfilePayload
) -> dict[str, tuple[str, str | None, bool | None]]:
    """Fallback-path filter: university_metadata directly, no alumni join --
    same shared requirement predicates, minus the alumni-specific
    dimensions (defensive value exclusion, nationality/residence), which
    have no university-side equivalent. Returns {master_university_id:
    (university_name, apply_url, scholarship_available)} -- same zero-extra-
    query reasoning as _hard_filter_alumni_candidates above."""
    predicates, params = _university_requirement_predicates(student, alias="um")
    where = " AND ".join(predicates) if predicates else "TRUE"
    sql = text(
        f"SELECT um.master_university_id, um.university_name, um.apply_url, "
        f"um.scholarship_available FROM university_metadata um WHERE {where}"
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(sql, params)).all()
    return {
        row.master_university_id: (row.university_name, row.apply_url, row.scholarship_available)
        for row in rows
    }


# ── 3rd matching tier: approved-recommendation corpus (docs/roadmap.md
# §9.15) -- same hard-filter/search/closeness-check shape as the alumni
# tier above, restricted to app/services/approved_corpus.py's real,
# counsellor-approved precedent rows instead of real alumni outcomes. ──


def _approved_recommendation_row_predicates(
    student: StudentProfilePayload,
) -> tuple[list[str], dict[str, object]]:
    """Mirrors _alumni_row_predicates exactly (defensive value-range
    exclusion + optional nationality/residence confirmed-mismatch
    exclusion) -- no master_university_id-not-null check needed here
    (unlike alumni_profiles, this table's own NOT NULL constraint already
    guarantees it, since every row is written FROM a specific approved
    candidate university, never a bare profile with no outcome yet)."""
    predicates = [
        "(ar.cgpa_percentage IS NULL OR ar.cgpa_percentage BETWEEN 0 AND 100)",
        "(ar.english_test_score IS NULL OR ("
        "(ar.english_test_type = 'ielts' AND ar.english_test_score BETWEEN 0 AND 9) OR "
        "(ar.english_test_type = 'pte' AND ar.english_test_score BETWEEN 10 AND 90) OR "
        "(ar.english_test_type = 'toefl' AND ar.english_test_score BETWEEN 0 AND 120) OR "
        "ar.english_test_type = 'other'))",
    ]
    params: dict[str, object] = {}

    if student.nationality:
        predicates.append(
            "(ar.nationality IS NULL OR LOWER(TRIM(ar.nationality)) = :student_nationality)"
        )
        params["student_nationality"] = student.nationality.lower().strip()

    if student.current_residence_country:
        predicates.append(
            "(ar.current_residence_country IS NULL "
            "OR LOWER(TRIM(ar.current_residence_country)) = :student_residence)"
        )
        params["student_residence"] = student.current_residence_country.lower().strip()

    return predicates, params


async def _hard_filter_approved_recommendations(
    engine: AsyncEngine, student: StudentProfilePayload
) -> dict[
    str,
    tuple[str, str, str | None, bool | None, float | None, str | None, str | None, float | None],
]:
    """Returns {corpus_id: (master_university_id, university_name, apply_url,
    scholarship_available, cgpa_percentage, grade_descriptor,
    english_test_type, english_test_score)} -- deliberately the SAME shape
    as _hard_filter_alumni_candidates, so meets_threshold below can reuse
    the exact same real closeness-check functions the alumni tier already
    uses. Only currently pinecone_status='synced' rows qualify (same
    "orphaned = no live vector to match against, or since-disavowed by a
    later flag" gate as alumni_profiles)."""
    uni_predicates, uni_params = _university_requirement_predicates(student, alias="um")
    corpus_predicates, corpus_params = _approved_recommendation_row_predicates(student)
    predicates = ["ar.pinecone_status = 'synced'", *corpus_predicates, *uni_predicates]
    params = {**corpus_params, **uni_params}
    sql = text(f"""
        SELECT ar.id, ar.master_university_id, um.university_name, um.apply_url,
               um.scholarship_available, ar.cgpa_percentage, ar.grade_descriptor,
               ar.english_test_type, ar.english_test_score
        FROM approved_recommendations ar
        JOIN university_metadata um ON um.master_university_id = ar.master_university_id
        WHERE {" AND ".join(predicates)}
        """)
    async with engine.connect() as conn:
        rows = (await conn.execute(sql, params)).all()
    return {
        row.id: (
            row.master_university_id,
            row.university_name,
            row.apply_url,
            row.scholarship_available,
            row.cgpa_percentage,
            row.grade_descriptor,
            row.english_test_type,
            row.english_test_score,
        )
        for row in rows
    }


# ── query text + embedding -- the student side of the vector search.
# "input_type": "query" (the e5 model's search-query mode) is used
# deliberately, distinct from the "passage" mode both existing embed call
# sites (alumni.py, scraping.py) use for indexing documents -- this is the
# first place in this codebase that ever needed the query-mode counterpart.
# ──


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


def _embed_query_sync(settings: Settings, text_: str) -> list[float]:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    embeddings = pinecone.inference.embed(
        model=settings.pinecone_embed_model,
        inputs=[text_],
        parameters={"input_type": "query", "truncate": "END"},
    )
    return embeddings[0].values


# ── Pinecone queries -- fresh client per call, dispatched via
# asyncio.to_thread, matching every existing Pinecone call site's
# convention exactly (none of them reuse app.state.clients.pinecone or
# cache an Index handle). ──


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
    optional (e.g. a student who only names a degree level); fall back to
    desired_degree_level alone rather than an empty string, so "MBA" alone
    still matches an MBA-tagged chunk."""
    return f"{student.desired_degree_level} {student.desired_course or ''}".strip()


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


# ── orchestration ──


async def _search_universities(
    engine: AsyncEngine,
    settings: Settings,
    student: StudentProfilePayload,
    query_embedding: list[float],
    *,
    exclude_university_ids: set[str],
    cap: int,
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
        raw_matches = await asyncio.to_thread(
            _query_universities_raw_sync, settings, query_embedding, list(candidate_pool.keys())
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
    (matching_reasoning.py) silently drops/overwrites whichever candidate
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

    matches = await asyncio.to_thread(
        _query_approved_recommendations_sync, settings, query_embedding, list(candidate_pool.keys())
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

    candidates: list[CandidateInput] = []
    used_university_ids: set[str] = set()
    # qualifying is already Pinecone-score-descending (a plain top_k query,
    # never re-sorted) -- same "first match for a university is its real
    # best-scoring one" dedup discipline as _build_alumni_candidates.
    for match in qualifying:
        if len(candidates) >= cap:
            break
        corpus_id = match.id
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
        if master_university_id in used_university_ids:
            continue
        chunks = await _fetch_grounding_chunks(
            engine, settings, query_embedding, master_university_id, student
        )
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
        used_university_ids.add(master_university_id)
    return candidates, qualifying_university_ids


# ── near-miss advisor mode (no_match only) -- real, deterministic gap
# computation. The LLM (matching_reasoning.generate_improvement_advice)
# never calculates or infers a gap; it only ever phrases the real numbers
# computed here. ──


def _cgpa_gap(
    student: StudentProfilePayload, min_cgpa_required: float | None
) -> NearMissGap | None:
    """Same ambiguous-scale handling as _academic_requirement_predicates:
    only ever a real, computable gap when min_cgpa_required is
    unambiguously a percentage scale (>10) -- a <=10 value could be on any
    of several real scales (4.0/5.0/10.0), and guessing which one risks
    reporting a fabricated gap. None means "no real gap to report," not
    "gap is zero.\" """
    if min_cgpa_required is None or min_cgpa_required <= 10 or student.cgpa is None:
        return None
    student_pct = (student.cgpa / student.cgpa_scale) * 100
    if student_pct >= min_cgpa_required:
        return None
    return NearMissGap(
        field="cgpa",
        required=min_cgpa_required,
        student_has=student_pct,
        gap_fraction=(min_cgpa_required - student_pct) / min_cgpa_required,
    )


def _ielts_gap(
    student: StudentProfilePayload, min_ielts_required: float | None
) -> NearMissGap | None:
    """Deliberate, same exact-test-type-only discipline as
    _academic_requirement_predicates's IELTS predicate: only ever compared
    when the student's own test IS ielts. No cross-test conversion table
    exists in this codebase (min_ielts_equivalent_required is a separate,
    unrelated field) -- a student who took PTE/TOEFL gets no ielts gap
    reported for a university that only states min_ielts_required, rather
    than the code guessing an equivalence."""
    if min_ielts_required is None or student.english_test is None:
        return None
    if student.english_test.test_type != "ielts":
        return None
    if student.english_test.score >= min_ielts_required:
        return None
    return NearMissGap(
        field="ielts",
        required=min_ielts_required,
        student_has=student.english_test.score,
        gap_fraction=(min_ielts_required - student.english_test.score) / min_ielts_required,
    )


def _pte_gap(student: StudentProfilePayload, min_pte_required: float | None) -> NearMissGap | None:
    """Same exact-test-type-only discipline as _ielts_gap -- a PTE
    requirement is never compared against an IELTS/TOEFL score, and never
    inferred via a cross-test equivalence."""
    if min_pte_required is None or student.english_test is None:
        return None
    if student.english_test.test_type != "pte":
        return None
    if student.english_test.score >= min_pte_required:
        return None
    return NearMissGap(
        field="pte",
        required=min_pte_required,
        student_has=student.english_test.score,
        gap_fraction=(min_pte_required - student.english_test.score) / min_pte_required,
    )


async def _fetch_near_miss_pool(
    engine: AsyncEngine, student: StudentProfilePayload, exclude_university_ids: set[str]
) -> dict[str, tuple[str, str | None, float | None, float | None, float | None]]:
    """Universities passing only the FIXED constraints (country/visa/budget)
    -- deliberately NOT excluding on CGPA/IELTS, so a real academic gap can
    be computed instead of silently excluded (see _fixed_constraint_predicates
    vs _academic_requirement_predicates). Returns {master_university_id:
    (university_name, apply_url, min_cgpa_required, min_ielts_required,
    min_pte_required)}."""
    predicates, params = _fixed_constraint_predicates(student, alias="um")
    where = " AND ".join(predicates) if predicates else "TRUE"
    sql = text(
        f"SELECT um.master_university_id, um.university_name, um.apply_url, "
        f"um.min_cgpa_required, um.min_ielts_required, um.min_pte_required "
        f"FROM university_metadata um WHERE {where}"
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(sql, params)).all()
    return {
        row.master_university_id: (
            row.university_name,
            row.apply_url,
            row.min_cgpa_required,
            row.min_ielts_required,
            row.min_pte_required,
        )
        for row in rows
        if row.master_university_id not in exclude_university_ids
    }


async def _find_near_miss_universities(
    engine: AsyncEngine,
    settings: Settings,
    student: StudentProfilePayload,
    query_embedding: list[float],
    exclude_university_ids: set[str],
) -> list[NearMissUniversity]:
    """Real, deterministic near-miss discovery for the no_match advisor
    path -- never inferred by the LLM. A near-miss university can carry
    either or both real gap types:
    1. Academic requirement gaps (cgpa/ielts/pte) -- computed directly from
       real university_metadata values against the student's own real
       numbers (_cgpa_gap/_ielts_gap/_pte_gap above).
    2. A content_match_score gap -- the same real vector search the normal
       fallback path runs, but surfacing a university whose real best score
       sits under university_match_threshold instead of discarding it (real
       finding, 2026-07-31: most real no_match cases in this dataset are
       this kind, not an academic-requirement gap -- see docs/roadmap.md).

    Only called from the true no_match branch, so a university with ZERO
    real gaps here cannot occur in practice: it would mean a university
    passing every constraint _hard_filter_universities also checks, with a
    real score already >= threshold -- which would have already produced a
    non-empty top_universities result upstream. The `if gaps` guard below is
    a defensive safety net, not something expected to ever trigger.

    Ranked by each university's WORST (largest) real gap_fraction across its
    failing dimensions, ascending -- the smallest real bottleneck first,
    i.e. most achievable. Capped at NEAR_MISS_MAX_CANDIDATES, not fewer if
    more are genuinely close."""
    pool = await _fetch_near_miss_pool(engine, student, exclude_university_ids)
    if not pool:
        logger.info("near-miss search: 0 universities pass fixed constraints")
        return []

    raw_matches = await asyncio.to_thread(
        _query_universities_raw_sync, settings, query_embedding, list(pool.keys())
    )
    best_by_university: dict[str, float] = {}
    for match in raw_matches:
        uid = match.metadata.get("master_university_id") if match.metadata else None
        if uid is None:
            continue
        if uid not in best_by_university or match.score > best_by_university[uid]:
            best_by_university[uid] = match.score

    near_misses: list[NearMissUniversity] = []
    for uid, (name, apply_url, min_cgpa, min_ielts, min_pte) in pool.items():
        gaps = [
            gap
            for gap in (
                _cgpa_gap(student, min_cgpa),
                _ielts_gap(student, min_ielts),
                _pte_gap(student, min_pte),
            )
            if gap is not None
        ]
        score = best_by_university.get(uid)
        if score is not None and score < settings.university_match_threshold:
            gaps.append(
                NearMissGap(
                    field="content_match_score",
                    required=settings.university_match_threshold,
                    student_has=score,
                    gap_fraction=(settings.university_match_threshold - score)
                    / settings.university_match_threshold,
                )
            )
        if gaps:
            near_misses.append(
                NearMissUniversity(
                    master_university_id=uid, university_name=name, apply_url=apply_url, gaps=gaps
                )
            )

    near_misses.sort(key=lambda u: max(g.gap_fraction for g in u.gaps))
    result = near_misses[:NEAR_MISS_MAX_CANDIDATES]
    logger.info(
        "near-miss search: %d pass fixed constraints, %d with a real computable gap, "
        "returning %d (capped at %d)",
        len(pool),
        len(near_misses),
        len(result),
        NEAR_MISS_MAX_CANDIDATES,
    )
    return result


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
    query_embedding = await asyncio.to_thread(_embed_query_sync, settings, query_text)

    candidate_map = await _hard_filter_alumni_candidates(engine, student)
    qualifying_university_ids = {uid for uid, *_rest in candidate_map.values()}
    alumni_matches = []
    if candidate_map:
        alumni_matches = await asyncio.to_thread(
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
    try:
        approved_candidates, approved_university_ids = await _search_approved_recommendations(
            engine,
            settings,
            student,
            query_embedding,
            exclude_university_ids=set(),
            cap=APPROVED_RECOMMENDATION_TOP_K,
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
    student_json = student.model_dump_json(exclude={"name", "email", "phone"})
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
    query_embedding = await asyncio.to_thread(_embed_query_sync, settings, _query_text(student))
    near_misses = await _find_near_miss_universities(
        engine, settings, student, query_embedding, exclude_university_ids=set()
    )
    if not near_misses:
        return MatchResult(path="no_match", message=NO_MATCH_MESSAGE)
    llm = get_structured_llm(settings)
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


# ── Fix 2 (2026-07-31): real alumni-candidate closeness check ──


def _infer_cgpa_percentage(cgpa: float) -> float:
    """alumni_cgpa has no stored scale (see this module's constants-block
    comment above) -- rather than guess an arbitrary one, this picks the
    SMALLEST scale from the platform's own already-recognized closed set
    (CgpaScale: 4.0/5.0/10.0/100.0 -- widget.py) that the raw value fits
    under: 3.6 -> 4.0 scale (90%), 8.5 -> 10.0 scale (85%), 72 -> 100.0
    scale (72%). Not perfectly certain (a 3.6 COULD genuinely be a 5.0-scale
    value in some real systems) -- but grounded in scales this platform
    already models, not an invented one, and this only ever feeds a soft
    tone-calibration signal (meets_threshold), never a hard filter or a raw
    number shown to the student."""
    for scale in (4.0, 5.0, 10.0, 100.0):
        if cgpa <= scale:
            return (cgpa / scale) * 100
    return cgpa  # unreachable in practice -- the SQL defensive check already bounds this to <=100


def _alumni_cgpa_is_close(student: StudentProfilePayload, alumni_cgpa: float | None) -> bool:
    """False whenever either side's real numeric CGPA is missing -- a
    missing value is "cannot confirm closeness," never treated as
    automatically close. alumni_cgpa's own validity (not garbage) is
    already SQL-guaranteed by _alumni_row_predicates' defensive BETWEEN 0
    AND 100 check before a row ever reaches this function; only presence
    and closeness are decided here. A qualitative-only alumni_grade_
    descriptor (no numeric alumni_cgpa) or a qualitative-only student
    grade_descriptor genuinely cannot be compared numerically -- no
    cross-system grade crosswalk exists anywhere in this codebase, and
    inventing one here would be exactly the kind of silent, ungrounded
    guess this fix exists to remove. Those cases fall through to False --
    the honest, conservative direction to err on."""
    if alumni_cgpa is None or student.cgpa is None:
        return False
    student_pct = (student.cgpa / student.cgpa_scale) * 100
    alumni_pct = _infer_cgpa_percentage(alumni_cgpa)
    return student_pct >= alumni_pct - ALUMNI_CGPA_CLOSENESS_MARGIN_PCT


def _prior_recommendation_cgpa_is_close(
    student: StudentProfilePayload, prior_cgpa_percentage: float | None
) -> bool:
    """Same real margin and comparison as _alumni_cgpa_is_close (reused,
    not duplicated: ALUMNI_CGPA_CLOSENESS_MARGIN_PCT), but WITHOUT
    _infer_cgpa_percentage's scale-guessing step -- approved_recommendations
    stores an already-normalized percentage, computed at corpus-write time
    from the source student's own real, KNOWN cgpa_scale
    (student_submissions.cgpa_scale). alumni_cgpa has no stored scale at
    all, which is the ONLY reason _infer_cgpa_percentage's guess exists;
    reusing that guess here would be strictly worse than the real data
    already available, not genuine code reuse."""
    if prior_cgpa_percentage is None or student.cgpa is None:
        return False
    student_pct = (student.cgpa / student.cgpa_scale) * 100
    return student_pct >= prior_cgpa_percentage - ALUMNI_CGPA_CLOSENESS_MARGIN_PCT


def _alumni_english_is_close(
    student: StudentProfilePayload,
    alumni_english_test_type: str | None,
    alumni_english_test_score: float | None,
) -> bool:
    """True whenever this dimension simply doesn't apply -- either side
    lacks a real, same-test-type score to compare, so English never
    independently vetoes a match it has no real data for (the CGPA check
    above remains the primary gate in that case). False ONLY when both
    sides genuinely HAVE a same-type test and the student's real score
    sits meaningfully below the alumnus's -- same exact-test-type-only
    discipline as _ielts_gap/_pte_gap, never a cross-test conversion."""
    if alumni_english_test_type is None or alumni_english_test_score is None:
        return True
    if student.english_test is None or student.english_test.test_type != alumni_english_test_type:
        return True
    margin = ALUMNI_ENGLISH_CLOSENESS_MARGIN.get(alumni_english_test_type)
    if margin is None:
        return True  # 'other' test type -- no real published scale to compare against
    return student.english_test.score >= alumni_english_test_score - margin


def _alumni_meets_threshold(
    student: StudentProfilePayload,
    alumni_cgpa: float | None,
    alumni_english_test_type: str | None,
    alumni_english_test_score: float | None,
) -> bool:
    """Fix 2 (2026-07-31): the real, additive check replacing the previous
    unconditional True for every alumni-backed candidate. True only when
    the student's own real academic profile is genuinely close to THIS
    alumnus's -- CGPA/grade closeness is the primary gate; English test
    closeness (when both sides have a comparable score) can independently
    veto it, but its absence never does."""
    return _alumni_cgpa_is_close(student, alumni_cgpa) and _alumni_english_is_close(
        student, alumni_english_test_type, alumni_english_test_score
    )


def _prior_recommendation_meets_threshold(
    student: StudentProfilePayload,
    prior_cgpa_percentage: float | None,
    prior_english_test_type: str | None,
    prior_english_test_score: float | None,
) -> bool:
    """The approved-recommendation tier's own real closeness check --
    _prior_recommendation_cgpa_is_close (above) for CGPA, and
    _alumni_english_is_close REUSED DIRECTLY (unchanged, zero adaptation
    needed: it's already generic over "some other real person's English
    test data," not alumni-specific in its actual logic despite the
    function name) for the English dimension. Same AND-combination as
    _alumni_meets_threshold -- CGPA closeness is the primary gate; English
    closeness (only when both sides have a comparable score) can
    independently veto it, but its absence never does."""
    return _prior_recommendation_cgpa_is_close(
        student, prior_cgpa_percentage
    ) and _alumni_english_is_close(student, prior_english_test_type, prior_english_test_score)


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
    candidates: list[CandidateInput] = []
    used_university_ids: set[str] = set()
    for match in qualifying_alumni:
        alumni_id = match.id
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
        if master_university_id in used_university_ids:
            continue
        story = await get_alumni_story(engine, alumni_id)
        if story is None:
            # this alumni_id no longer exists (e.g. deleted between the hard
            # filter and this fetch) -- drop just this one candidate, never
            # fail the whole request over it (same per-record isolation as
            # the defensive CGPA/English-score exclusion above).
            continue
        chunks = await _fetch_grounding_chunks(
            engine, settings, query_embedding, master_university_id, student
        )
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
        used_university_ids.add(master_university_id)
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
    candidates: list[CandidateInput] = []
    for master_university_id, _score, meets_threshold in top_universities:
        university_name, apply_url, scholarship_available = qualifying_universities[
            master_university_id
        ]
        chunks = await _fetch_grounding_chunks(
            engine, settings, query_embedding, master_university_id, student
        )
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
    query_embedding = await asyncio.to_thread(_embed_query_sync, settings, _query_text(student))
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
    llm = get_structured_llm(settings)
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
        closing_advice=ranking_result.closing_advice,
        improvement_advice=improvement_advice,
        data_quality_note=ranking_result.data_quality_note,
    )
