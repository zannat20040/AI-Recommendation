"""Shared tunables for the matching engine (app/services/matching.py and its
matching_filters.py/matching_retrieval.py/matching_near_miss.py/
matching_closeness.py siblings) -- pulled into one module so every piece of
the pipeline importing a subset of these numbers does so from one place,
without matching.py's orchestration layer and its utility siblings needing
to import from each other just to share a constant."""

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

NO_MATCH_MESSAGE = (
    "No strong match was found among current alumni or university records for this profile."
)
