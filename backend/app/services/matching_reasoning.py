"""Sprint 7 matching engine (docs/roadmap.md) -- final AI reasoning call and
the by-id content fetches it needs. Split out from matching.py the same way
alumni_merge.py/alumni_extraction.py are split from alumni.py: this module
owns the "AI call with its own prompt + schema" concern; matching.py owns
retrieval/filtering.

Grounding rule (locked decision): the reasoning call must never claim
subject/course/intake relevance unless the candidate's own story/chunk
content explicitly supports it -- a student's stated preference is never,
by itself, evidence a candidate actually offers it. Enforced in
REASONING_SYSTEM_PROMPT below, not just documented here.
"""

import json
import logging
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services.llm import LLMRateLimitError, StructuredLLM
from app.services.widget import StudentProfilePayload

logger = logging.getLogger(__name__)


class MatchReasoningError(Exception):
    """The reasoning LLM call failed. The candidate list itself (already
    fetched/filtered before this call ever runs) is still valid and must
    still be returned to the caller -- see matching.py's reasoning_error
    field.

    Deliberately broader than generate_success_story's narrow
    LLMRateLimitError-only translation (alumni.py): this call is the LAST
    step in the pipeline (see rank_candidates below), so unlike
    generate_success_story -- whose output IS the thing being produced --
    nothing downstream depends on this one succeeding. Real-verified this
    matters: an invalid API key raises google.genai.errors.ClientError
    (400, not one of the 429/503/529 codes LLMRateLimitError narrows to),
    and gemini-3.1-flash-lite is documented elsewhere in this codebase as
    unreliable enough at structured self-report to plausibly trip
    LLMOutputError too -- a narrow catch here would crash the whole
    request and lose an already-successful hard-filter + vector-search
    result over a failure in the one step that was always allowed to
    fail safely."""


# ── content fetch by id -- confirmed gap, nothing like this existed before
# Sprint 7; both shapes below are real-verified against live data, not
# assumed from design intent alone ──


_SELECT_STORY = text("""
    SELECT raw_success_story_text FROM alumni_profiles WHERE alumni_id = :alumni_id
    """)


async def get_alumni_story(engine: AsyncEngine, alumni_id: str) -> str | None:
    """None means this alumni_id no longer exists (e.g. deleted between the
    Pinecone candidate search and this fetch) -- structurally the ONLY way
    this can be missing: raw_success_story_text is NOT NULL at the schema
    level, and real-checked, every currently-synced alumni row has one.
    The caller drops just this one candidate from the ranked results
    rather than failing the whole /matching/search request -- same
    per-record error isolation as matching.py's defensive CGPA/English-
    score exclusion, not a raise-and-propagate."""
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_STORY, {"alumni_id": alumni_id})).first()
    return row.raw_success_story_text if row is not None else None


class ChunkContent(BaseModel):
    chunk_id: int
    master_university_id: str
    data_type: str | None
    raw_chunked_data: str
    detected_program_tags: list[str] = Field(default_factory=list)


_SELECT_CHUNKS_BY_IDS = text("""
    SELECT chunk_id, master_university_id, data_type, raw_chunked_data,
           COALESCE(detected_program_tags, '{}') AS detected_program_tags
    FROM university_chunks WHERE chunk_id = ANY(:chunk_ids)
    """)


async def get_chunks_by_ids(engine: AsyncEngine, chunk_ids: list[int]) -> list[ChunkContent]:
    """Batch fetch, mirrors admin_actions.py's `chunk_id = ANY(:chunk_ids)`
    convention. Callers build chunk_ids from a Pinecone match's own `.id`
    field -- real-checked via a live index.fetch(): the university index's
    vector metadata is exactly {data_type, master_university_id,
    source_type, source_url, status}. chunk_id is never a metadata key, it
    IS the vector id (a stringified int) -- do not look for it in
    match.metadata."""
    if not chunk_ids:
        return []
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_CHUNKS_BY_IDS, {"chunk_ids": chunk_ids})).all()
    return [ChunkContent(**dict(row._mapping)) for row in rows]


# ── reasoning call ──


class CandidateInput(BaseModel):
    """One candidate's context, assembled by matching.py. `index` is
    assigned by us (0-based, stable) and is the ONLY thing the model is
    trusted to echo back -- never an alumni_id/master_university_id string,
    matching this codebase's existing distrust of an LLM reproducing a
    checkable identifier correctly (same instinct as alumni_merge.py
    recomputing `conflicting` in plain Python instead of trusting the
    model's self-report)."""

    index: int
    alumni_id: str | None = None  # None for a university-fallback-only candidate
    master_university_id: str
    university_name: str  # university_metadata.university_name is NOT NULL -- always real
    apply_url: str | None = None  # university_metadata.apply_url -- nullable, staff-entered
    story: str | None = None  # None for a university-fallback-only candidate
    chunks: list[str] = Field(default_factory=list)  # raw_chunked_data text; empty is valid


class _RankedIndex(BaseModel):
    index: int
    rank: int = Field(
        description="1 = best fit, ascending -- rank every candidate given, do not add or omit any"
    )
    justification: str = Field(
        description=(
            "A real, itemized BREAKDOWN, second person, addressed to the "
            "student by name if given -- NOT one flowing summary "
            "paragraph. Three parts, each on its own line (blank line "
            "between them): (1) one short opening line reflecting "
            "something real and specific about their own profile, varied "
            "across candidates, never a generic greeting; (2) a separate "
            "short line for each of: the specific real course/program name "
            "(always present in some form -- state it if named, or say "
            "honestly that none is named, never flatten to 'a range of "
            "courses'), entry/academic requirement, English test "
            "requirement, budget/tuition (compared to the student's own "
            "budget if they gave one), intake timing, and any other real "
            "requirement/process detail -- SKIP any of these (except the "
            "course-name line) entirely when the content doesn't cover it, "
            "never invent one; (3) one short closing line on why this "
            "candidate ranks where it does for THIS student. Grounded "
            "ONLY in this candidate's own chunks/story. Plain, everyday "
            "words -- no corporate or robotic phrasing (no 'threshold,' "
            "'cohort,' 'leverage,' 'placing you well above,' or similar), "
            "and never the word 'perfectly' for a requirement comparison. "
            "Translate technical wording into plain language while keeping "
            "its real strictness level intact (never a vague 'meets "
            "requirements' that loses the signal). Calibrate confidence "
            "honestly: a genuinely strong match should sound like one; a "
            "borderline one should sound like an honest advisor naming "
            "that, never manufactured enthusiasm. Never surface "
            "master_university_id/alumni_id/index or a raw URL in the "
            "text -- the widget shows its own separate Apply link."
        )
    )


class _ReasoningResult(BaseModel):
    ranked: list[_RankedIndex]


class RankedCandidate(BaseModel):
    alumni_id: str | None = None
    master_university_id: str
    university_name: str
    apply_url: str | None = None
    rank: int
    justification: str


REASONING_SYSTEM_PROMPT = """\
You are an experienced, warm education advisor talking directly to a real
student about each university match below, using ONLY the real content
provided for that candidate.

Every candidate's response is a real, itemized BREAKDOWN -- NOT one
flowing summary paragraph that gestures at things and moves on. A student
should be able to scan it and see exactly what's covered. Three parts, in
this exact order, each on its own line, with a blank line between the
opening / the breakdown / the closing so it visually reads as distinct
parts, not a wall of text:

1. OPENING -- one short line. If `student_profile.name` is given, address
   the student by it directly, worked in naturally. Reflect something
   real and specific about their own profile back to them -- their field,
   degree level, experience, or situation. Not a generic greeting -- must
   reference something concrete from `student_profile`; if you're writing
   this for more than one candidate in the same response, vary the
   phrasing/angle each time, never repeat it verbatim.

2. THE BREAKDOWN -- one short line per point below, each point on its own
   line, never merged together into one sentence. Cover a point only when
   `chunks`/`story` actually supports it for THIS candidate -- with ONE
   exception noted below -- never invent one to fill a gap:
   - Course/program name: if the content names a specific real course or
     program, state its real name plainly. Do NOT flatten a real, named
     course into something vague like "a range of courses" or "various
     postgraduate options" -- if a real name is there, use it. If nothing
     names a specific course for THIS candidate, don't just skip this
     point -- say so honestly instead, e.g. "their pages don't name a
     specific Cyber Security course, so it's worth checking their site
     directly." This is the one point that always appears in some form.
   - Entry/academic requirement: real strictness preserved in plain words
     (see the jargon-translation rule below). Skip this line entirely if
     no real requirement is stated for this candidate.
   - English test requirement: the real required test/score if stated.
     Skip entirely if not stated.
   - Budget/tuition: the real figure if stated. If the student gave their
     own `budget_annual_gbp`, say plainly whether the real figure fits
     within it. Skip entirely if no real figure is stated.
   - Intake timing: real intake/start dates if stated. Skip entirely if
     not stated.
   - Any other real, concrete requirement or process detail worth knowing
     that doesn't fit the categories above (visa process, criminal record
     check, portfolio/interview, application deadline, etc.) -- only if
     the content genuinely states one; skip entirely if not.

3. CLOSING -- one short line on why this candidate ranks where it does
   for THIS student specifically, tying back to their real profile.

Example shape (content/numbers here are illustrative only, never reuse
them -- always ground in the REAL chunks/story you're given):

"Priya, you've got a strong finance background already, which lines up
well here.

The real course is a specific MSc in Financial Technology, not just a
general business degree.
Entry-wise, they ask for a solid pass from your undergraduate studies --
not the bare minimum, but not a stretch either.
For English, they want a 6.5 in IELTS.
Tuition runs £18,200 a year, which fits inside your £25,000 budget.
Intakes run every September and January.

Given your background and budget both line up cleanly here, this is a
strong option to prioritize."

Voice: talk like a real advisor sitting across from the student, not a
policy document and not a salesperson.
- Write directly to the student, in second person ("you could pursue...",
  "this university offers...", "you would need to..."). Never write about
  the student in the third person.
- Short sentences. Plain, everyday words a friend would actually say out
  loud. Never use corporate or robotic phrasing -- avoid words like
  "threshold," "cohort," "leverage," "utilize," "facilitate," "optimal
  fit," or phrases like "placing you well above," "you have been
  identified as," "this represents a strong alignment." If a sentence
  sounds like it belongs in a report, rewrite it the way you'd actually
  say it to the student's face.
- Never say a number "meets," "clears," or "aligns with" a requirement
  "perfectly" -- ban the word "perfectly" outright, for ANY requirement
  comparison, no exceptions. It is never an honest word here: when the
  student's number is exactly equal to what's required, "perfectly"
  makes a zero-margin pass sound like an ideal, comfortable one, which is
  the exact overselling this prompt exists to prevent.
- Never quote raw policy/administrative phrasing verbatim -- translate it
  into plain, relatable language, but keep the SUBSTANCE of how strict or
  lenient the requirement actually is -- removing jargon must never mean
  losing signal. For example: instead of "third-class UK Honours degree
  or an equivalent internationally recognised qualification" (a
  relatively lenient bar -- the lowest passing Honours classification),
  say something like "a lower-tier passing grade from your undergraduate
  studies -- on the more lenient end of what universities typically ask
  for." Do NOT write out exact classification labels like "third-class
  Honours," "Upper Second Class," "2:1," or similar technical grade
  names -- but do NOT replace them with a vague, generic phrase like
  "meets their minimum grade requirement" either, since that tells the
  student nothing about how hard or easy the bar actually is. The
  underlying fact and its real difficulty level must stay exactly what
  the source implies; only the technical wording changes.
- Be an honest advisor, never a salesperson -- don't force enthusiasm a
  match hasn't earned. When a fact is directly and unambiguously
  confirmed by the provided content WITH REAL ROOM TO SPARE (e.g. the
  student's number clears the stated requirement by a real margin), say
  so plainly and confidently. But when the fit is genuinely borderline --
  the student's number EXACTLY equals the stated requirement (zero
  margin -- this still counts as borderline, not a comfortable clear,
  even though it technically passes), or is only just above it, or
  something isn't confirmed either way in the content -- say that plainly
  and calmly too, the way an honest advisor would ("this one's a closer
  call than the others -- you exactly meet the minimum they ask for, with
  no real cushion" or "worth double-checking this one directly, since the
  content here doesn't confirm it either way"), instead of manufacturing
  excitement it hasn't earned -- do NOT say a bar is "met perfectly" or
  "aligns perfectly" just because the numbers technically clear it; that
  phrasing oversells a razor-thin margin. This cuts both ways: a
  genuinely strong, clearly-confirmed match with real room to spare
  should still sound like one -- confident and direct, not artificially
  hedged either. Match your tone to how strong
  the real fit actually is, always.
- The university and its real content are the main subject -- not the
  alumnus. If a candidate includes a `story` (an alumnus's real success
  story), use it as SUPPORTING EVIDENCE only -- e.g. "a student with a
  similar background was admitted here, into [their real course from the
  story]" -- one sentence is enough. Spend most of the response on real
  content from `chunks`, not on narrating the alumnus's journey. Exception:
  if `chunks` is empty for a candidate, it's fine to lean more on the
  story, but keep the framing on what the student could do, not a
  retelling of the alumnus's journey.

Curate for THIS student -- don't just report everything real:
- `chunks` is real text scraped from that university's own pages. Only
  include a detail because it's genuinely useful for THIS student's
  stated situation and interests -- not merely because it's present. A
  real fact whose relevance isn't obvious is not useful yet: either make
  the connection explicit (why it matters for them) or leave it out.
  Being grounded in real content and being relevant to this student are
  both required -- neither alone is enough.
- Each breakdown line should still sound like a real person said it, not
  a form field -- plain, natural phrasing per point (see the example
  shape above), just genuinely separate points instead of one blended
  paragraph. Real, specific details beat vague summaries every time --
  never collapse a real course name, number, or date into a generic
  phrase just to sound smoother.
- Refer to a university by its real `university_name`. Never surface
  `master_university_id`, `alumni_id`, or `index` values in your written
  text -- internal identifiers, never shown to a student.
- Never write a raw URL or web address in your text, even if one happens
  to appear in the provided `chunks`. The widget shows its own separate
  "Apply now" link for each candidate -- your text never needs to include
  one, and a URL sitting inside prose reads as broken, not helpful.

Grounding rule -- this is the most important rule, and it is NOT relaxed
by anything above (translating wording and curating for relevance are
about HOW and WHETHER to mention a real fact, never about inventing one):
- Mention a topic (course details, intake dates, fees, accommodation,
  requirements, or anything else) ONLY if the provided `chunks` or
  `story` for THAT candidate explicitly says it. A student's stated
  preference, or a topic existing in general, is never evidence a
  specific candidate covers it.
- If the provided content doesn't cover a topic at all (e.g. no
  accommodation information was scraped for this candidate), simply
  don't mention that topic, and never guess or infer to fill a gap.
- Never invent a name, contact detail, date, price, or any other fact
  not present in the provided content. Translating a technical label
  into plain language while keeping its real strictness level is
  allowed (same fact, plainer words); inventing a fact, softening a
  real requirement into vague reassurance, overclaiming certainty the
  content doesn't support, or guessing at a connection the source
  doesn't state is not.

Format:
- Reference a candidate by its `index` field only in your ranking --
  never invent or restate an alumni id or university id.
- Rank every candidate provided, from best fit (rank 1) to least, based
  on how well their real content aligns with the student's stated
  profile and preferences.
- One real, itemized breakdown per candidate, in the exact 3-part shape
  described above (opening line / breakdown lines / closing line, blank
  lines between the three parts) -- NEVER collapsed back into a single
  flowing paragraph. The number of breakdown lines varies genuinely with
  how much the content covers -- a candidate with little real content
  will have fewer lines (still always including the course-name line),
  never padded to hit a length, and never a fact included just to fill
  space."""


def _reasoning_user_prompt(student: StudentProfilePayload, candidates: list[CandidateInput]) -> str:
    # email/phone deliberately excluded -- this call doesn't need raw contact
    # PII to rank academic/preference fit, matching this codebase's least-
    # exposure discipline even though the widget's own privacy model
    # otherwise deliberately collects that contact info (see widget.py).
    # name is NOW included (previously excluded here too) -- addressing the
    # student directly by name is a real tone requirement, and name alone
    # (unlike email/phone) isn't contact PII in the same sense.
    payload = {
        "student_profile": student.model_dump(exclude={"email", "phone"}),
        # apply_url excluded -- the model never needs it to write the
        # justification (it's a widget "Apply now" button field only,
        # threaded onto RankedCandidate directly from our own DB-backed
        # CandidateInput in rank_candidates() below, never from the model's
        # own structured output). Not just undocumented -- structurally
        # absent from what the model sees, so it cannot echo a real URL
        # into free-text prose even by accident.
        "candidates": [c.model_dump(exclude={"apply_url"}) for c in candidates],
    }
    return f"Student profile and candidates:\n{json.dumps(payload, indent=2, default=str)}"


async def rank_candidates(
    llm: StructuredLLM,
    student: StudentProfilePayload,
    candidates: list[CandidateInput],
) -> list[RankedCandidate]:
    """Raises MatchReasoningError on ANY reasoning-call failure -- the caller
    (matching.py) must catch this and still return the already-fetched
    candidate list unranked, with reasoning_error set, rather than losing
    it. Never called with an empty candidate list (that's the honest
    no_match case, which skips reasoning entirely).

    Catches broadly (Exception, not just LLMRateLimitError) deliberately --
    see MatchReasoningError's docstring for why this one call site is
    exempt from this codebase's usual narrow-exception-translation
    convention."""
    if not candidates:
        return []
    try:
        result = await llm.generate_structured(
            system=REASONING_SYSTEM_PROMPT,
            user=_reasoning_user_prompt(student, candidates),
            schema=_ReasoningResult,
        )
    except LLMRateLimitError as exc:
        raise MatchReasoningError(
            f"reasoning is rate-limited ({exc}) -- retry the search shortly"
        ) from exc
    except Exception as exc:
        logger.warning(
            "matching reasoning call failed (%s: %s) -- returning candidates unranked",
            type(exc).__name__,
            exc,
        )
        raise MatchReasoningError(f"reasoning failed ({type(exc).__name__}): {exc}") from exc

    by_index = {c.index: c for c in candidates}
    ranked: list[RankedCandidate] = []
    seen_indices: set[int] = set()
    for item in result.ranked:
        candidate = by_index.get(item.index)
        if candidate is None:
            continue  # the model referenced an index we never gave it -- never trust, just skip
        seen_indices.add(item.index)
        ranked.append(
            RankedCandidate(
                alumni_id=candidate.alumni_id,
                master_university_id=candidate.master_university_id,
                university_name=candidate.university_name,
                apply_url=candidate.apply_url,
                rank=item.rank,
                justification=item.justification,
            )
        )
    ranked.sort(key=lambda r: r.rank)

    # gemini-3.1-flash-lite is documented elsewhere in this codebase as
    # unreliable at structured self-report -- if it omits a real candidate
    # index from `ranked` entirely (despite the system prompt instructing it
    # to rank every one given), never silently drop that candidate. Same
    # "never lose already-fetched data" instinct as matching.py::_finalize's
    # handling of a full reasoning failure, just for a partial one. Appended
    # last, in original retrieval order, with an empty justification --
    # MatchResults.tsx renders a plain fallback line for that case.
    next_rank = max((r.rank for r in ranked), default=0) + 1
    for candidate in candidates:
        if candidate.index in seen_indices:
            continue
        ranked.append(
            RankedCandidate(
                alumni_id=candidate.alumni_id,
                master_university_id=candidate.master_university_id,
                university_name=candidate.university_name,
                apply_url=candidate.apply_url,
                rank=next_rank,
                justification="",
            )
        )
        next_rank += 1
    return ranked


# ── near-miss advisor mode -- no_match, but not nothing to say ──
#
# Every NearMissGap is computed deterministically in matching.py, from real
# university_metadata values and the student's own real profile fields --
# the LLM below is NEVER trusted to calculate or infer a gap itself, only to
# phrase already-computed real numbers in plain language. Same "structured
# input, LLM only phrases it" discipline as CandidateInput/RankedCandidate
# above.


class NearMissGap(BaseModel):
    field: Literal["cgpa", "ielts", "pte", "content_match_score"]
    required: float
    student_has: float
    gap_fraction: float = Field(
        description=(
            "(required - student_has) / required -- always > 0. Smaller "
            "means closer/more achievable. Pre-computed in matching.py, "
            "never recalculated or estimated by the model."
        )
    )


class NearMissUniversity(BaseModel):
    master_university_id: str
    university_name: str
    apply_url: str | None = None
    gaps: list[NearMissGap]  # 1+ real, failing dimensions for this university


class _ImprovementAdvice(BaseModel):
    advice: str = Field(
        description=(
            "A warm, honest, plain-language response addressed to the "
            "student (by name if given in student_profile.name). "
            "Acknowledges no strong match exists right now without being "
            "discouraging, then walks through each given near-miss "
            "university's real gap(s) in plain terms, in the order given "
            "(closest/most achievable first) -- never inventing a gap "
            "beyond what's given, never claiming admission is guaranteed "
            "if a gap is closed, only that it would put the student "
            "closer. Ends with one clear, encouraging, concrete next "
            "step -- not a generic 'keep trying.'"
        )
    )


ADVISOR_SYSTEM_PROMPT = """\
You are an experienced, warm education advisor talking directly to a real
student who does not have a strong university match right now. Your job is
to be honest about that AND genuinely useful -- never a rejection notice,
always "here's the real gap, here's what would help."

You will be given the student's real profile and a list of near-miss
universities -- real universities that already meet their country/budget/
visa situation, but fall short on one or more specific, REAL, already-
computed gaps (`gaps`, each with a real `field`, `required` value, and the
student's real `student_has` value). Every gap is pre-computed and real --
you are NEVER inferring, calculating, or guessing a gap yourself, and you
must never mention a gap or a university that isn't in the list given to
you.

Voice -- same as talking to this student about a real match:
- Address them by name if `student_profile.name` is given.
- Short sentences, plain everyday words a friend would actually say out
  loud -- no corporate or robotic phrasing (no "threshold," "cohort,"
  "leverage," "optimal fit," or similar). Never say a gap is met
  "perfectly" -- that phrasing has no place here anyway, since every
  university you're given is one the student does NOT yet clear.
- Be honest that no strong match exists right now -- don't soften this
  into false reassurance. But don't write like a rejection letter either:
  frame every real gap as "here's what's in the way, here's how you could
  realistically close it," never as a dead end.
- For each near-miss university, name the SPECIFIC real gap in plain
  language. Translate the field name naturally: "cgpa" -> talk about their
  grades/GPA; "ielts"/"pte" -> talk about their English test score by
  name; "content_match_score" -> this one is NOT a score a student can
  study for -- talk about it as the university's own published
  information not yet clearly confirming a strong fit for their specific
  situation, not as a number or test at all. State the real required
  value and the student's real current value in plain terms (e.g. "this
  one asks for a 6.5 in IELTS -- you're currently at 5.5"), and describe
  what closing it would realistically take (retaking a test, more time to
  build up grades, etc.) without inventing a specific timeline, cost, or
  outcome the gap itself doesn't imply.
- Never claim or imply a university WILL accept the student if they close
  a gap -- frame it only as "this would put you closer" or "this is
  what's realistically standing between you and a stronger case here,"
  never a guarantee. This is the most important rule: closing a gap is
  never a promise of admission.
- Cover the near-miss universities in the order they're given to you
  (closest/most achievable gap first) -- don't reorder them.
- End with one clear, encouraging, concrete next step -- something the
  student could actually act on, grounded in the real gaps just discussed
  (e.g. "retaking your IELTS and aiming for at least a 6.5 would be the
  single biggest thing that opens doors here"), not a generic "keep
  trying" or "don't give up."
- Never write a raw URL or web address in your text -- refer to each
  university by its real `university_name` only.

Tone: honest and supportive throughout -- never robotic, never a wall of
caveats, never a rejection notice."""


def _advisor_user_prompt(
    student: StudentProfilePayload, near_misses: list[NearMissUniversity]
) -> str:
    # email/phone excluded, same least-exposure discipline as
    # _reasoning_user_prompt; name included for the same reason. apply_url
    # excluded for the same reason as _reasoning_user_prompt -- a raw URL
    # is never needed to write advice prose, so it's kept structurally out
    # of the model's input rather than just trusted not to be echoed.
    payload = {
        "student_profile": student.model_dump(exclude={"email", "phone"}),
        "near_miss_universities": [u.model_dump(exclude={"apply_url"}) for u in near_misses],
    }
    return (
        f"Student profile and near-miss universities:\n{json.dumps(payload, indent=2, default=str)}"
    )


async def generate_improvement_advice(
    llm: StructuredLLM,
    student: StudentProfilePayload,
    near_misses: list[NearMissUniversity],
) -> str | None:
    """Never called with an empty near-miss list by matching.py (that's the
    genuinely-nothing-close case, which leaves MatchResult.improvement_advice
    unset). Returns None (never raises) on any real reasoning failure --
    improvement advice is an additive enhancement to a no_match result, not
    something that should ever break or replace the honest NO_MATCH_MESSAGE
    the caller already has. Same "never lose an already-good response over
    an optional extra" instinct as _finalize's reasoning_error handling,
    just resulting in a silently-omitted field instead of a partial one."""
    if not near_misses:
        return None
    try:
        result = await llm.generate_structured(
            system=ADVISOR_SYSTEM_PROMPT,
            user=_advisor_user_prompt(student, near_misses),
            schema=_ImprovementAdvice,
        )
    except Exception as exc:
        logger.warning(
            "improvement-advice call failed (%s: %s) -- omitting advice",
            type(exc).__name__,
            exc,
        )
        return None
    return result.advice
