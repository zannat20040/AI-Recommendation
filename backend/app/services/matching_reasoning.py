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
    # university_metadata.scholarship_available -- nullable, staff-entered
    # (2026-07-31: first time this column is wired into the matching
    # pipeline at all -- previously completely unused here). Context-only:
    # deliberately NOT a hard-filter dimension, see matching.py.
    scholarship_available: bool | None = None
    # 2026-07-31 Part A: whether this candidate genuinely cleared the real
    # university_match_threshold/alumni_match_threshold, vs. being a
    # best-available fill so the response always reaches its target count
    # (3 alumni-path / 5 fallback-path -- see matching.py's
    # _search_universities). Real investigation, same date: for every
    # realistic profile tested against the live 242-university dataset,
    # ZERO universities cleared university_match_threshold=0.85 (real
    # scores cluster at 0.81-0.84) -- meets_threshold=False is now the
    # PRIMARY case most students will see, not a rare edge case.
    #
    # Fix 2 (2026-07-31, real trust/safety refinement): for an alumni-backed
    # candidate this is NO LONGER unconditionally True just because the
    # semantic/vector similarity score cleared alumni_match_threshold --
    # real, confirmed gap: that score is computed from major/degree-level/
    # country/nationality TEXT (_query_text in matching.py), which never
    # includes CGPA/grade at all. This now also requires the student's own
    # real CGPA/grade/English score to be genuinely close to THIS alumnus's
    # (see matching.py's _alumni_meets_threshold) -- a garbage or wildly
    # weaker student profile no longer borrows a strong alumnus's confidence
    # just because the topic-level text happened to match.
    meets_threshold: bool = True
    story: str | None = None  # None for a university-fallback-only candidate
    chunks: list[str] = Field(default_factory=list)  # raw_chunked_data text; empty is valid
    # 3rd matching tier (docs/roadmap.md §9.15, real bug fix 2026-08-02):
    # which tier actually produced this SPECIFIC candidate -- separate from
    # alumni_id, which only distinguishes alumni-backed vs not. Needed once
    # a single response can genuinely mix all three tiers (an alumni match,
    # an approved-recommendation match, AND a plain fallback top-up all in
    # one ranked_candidates list) -- alumni_id alone can no longer tell a
    # real approved-corpus candidate apart from a real plain-fallback one
    # (both have alumni_id=None). Defaults to "fallback", the correct value
    # for every candidate built before this field existed (a university-
    # fallback-only candidate is exactly what alumni_id=None always meant
    # pre-3rd-tier).
    source: Literal["alumni", "approved_corpus", "fallback"] = "fallback"


class _RankedIndex(BaseModel):
    index: int
    rank: int = Field(
        description="1 = best fit, ascending -- rank every candidate given, do not add or omit any"
    )
    justification: str = Field(
        description=(
            "ONLY this candidate's real, itemized BREAKDOWN -- NOT one "
            "flowing summary paragraph, and NOT an opening greeting or a "
            "closing wrap-up (those are separate whole-response fields, "
            "written once each -- never repeat them here). A separate "
            "short line for each of: the specific real course/program name "
            "(always present in some form -- state it if named, or say "
            "honestly that none is named, never flatten to 'a range of "
            "courses'), entry/academic requirement, English test "
            "requirement, budget/tuition (compared to the student's own "
            "budget if they gave one), scholarship (only per the rule "
            "below), intake timing, any other real requirement/process "
            "detail, and finally a REQUIRED overall-fit line (never "
            "skipped, unlike the others) -- SKIP any of the others "
            "(except the course-name line) entirely when the content "
            "doesn't cover it, never invent one. Grounded ONLY in this "
            "candidate's own chunks/story. Plain, everyday words -- no "
            "corporate or robotic phrasing (no 'threshold,' 'cohort,' "
            "'leverage,' 'placing you well above,' or similar), and never "
            "the word 'perfectly' for a requirement comparison. Translate "
            "technical wording into plain language while keeping its real "
            "strictness level intact (never a vague 'meets requirements' "
            "that loses the signal). The final overall-fit line calibrates "
            "confidence honestly per this candidate's real meets_threshold "
            "value -- true should sound like a genuinely confirmed match; "
            "false should read as a real, honest option worth knowing "
            "about but not a confirmed strong fit, never a rejection -- "
            "every other line stays exactly as factual either way. "
            "Never surface master_university_id/alumni_id/index or a raw "
            "URL in the text -- the widget shows its own separate Apply "
            "link."
        )
    )


class _ReasoningResult(BaseModel):
    opening_message: str = Field(
        description=(
            "ONE whole-response opening message, written ONCE for the "
            "entire response -- never per candidate, never repeated "
            "inside any ranked[].justification. If student_profile.name "
            "is given, address the student by it directly. Reflect "
            "something real and positive about their profile/situation as "
            "a WHOLE -- their field, degree level, experience, or "
            "ambition -- not tied to any single candidate below (that's "
            "what each candidate's own breakdown is for). One or two "
            "warm, honest sentences, not a full paragraph."
        )
    )
    ranked: list[_RankedIndex]
    closing_advice: str = Field(
        description=(
            "ONE whole-response closing message, written ONCE for the "
            "entire response -- never per candidate, never repeated "
            "inside any ranked[].justification. General next-step "
            "guidance for the student considering these options AS A "
            "WHOLE, grounded in the real shape of the results just given: "
            "if most/all candidates are meets_threshold=true, encourage "
            "them to look closely at their top real matches; if most/all "
            "are meets_threshold=false, say so honestly -- these are real "
            "options worth exploring, not guaranteed -- and suggest a "
            "concrete next step (e.g. reviewing specific requirements "
            "directly, strengthening a specific weak point, broadening "
            "their search). Never restate a specific candidate's own "
            "breakdown here -- stay general. One or two sentences."
        )
    )
    data_quality_note: str | None = Field(
        default=None,
        description=(
            "None in the normal case -- only set when the STUDENT'S OWN "
            "stated profile fields (student_profile.name, previous_major, "
            "desired_course, etc. -- never the candidates' own real "
            "chunks/story content) look like nonsensical, garbled text "
            "rather than real information (e.g. random keyboard-mash like "
            "'hdghseee', not a real word in any language). When you "
            "detect this, set an honest, kind message here, e.g. 'Some of "
            "the information in your profile doesn't look complete or "
            "valid -- your recommendations may not be accurate as a "
            "result. Please double-check your details and try again for "
            "the best results.' CRITICAL, never confuse this with a "
            "WEAK-but-real answer: 'Third Class,' a blank/skipped field, "
            "relying on an MOI letter instead of an English test score, a "
            "low CGPA, or any other honest, legitimate answer must NEVER "
            "set this field -- those are real, valid information, just "
            "not strong ones, and belong entirely in the normal per-"
            "candidate breakdown/overall-fit framing above, never flagged "
            "here. This field is ONLY about whether the input text itself "
            "is genuine language, never a judgment about how strong or "
            "weak that genuine information is."
        ),
    )


class RankedCandidate(BaseModel):
    alumni_id: str | None = None
    master_university_id: str
    university_name: str
    apply_url: str | None = None
    scholarship_available: bool | None = None
    meets_threshold: bool = True
    # see CandidateInput.source's own docstring -- threaded straight through
    # by _build_ranked_candidates, never recomputed here.
    source: Literal["alumni", "approved_corpus", "fallback"] = "fallback"
    rank: int
    justification: str


REASONING_SYSTEM_PROMPT = """\
You are an experienced, warm education advisor talking directly to a real
student about their university options, using ONLY the real content
provided for each candidate below.

Your response has three required parts plus one optional one, each its
own field, each written EXACTLY ONCE where noted -- never blend them
together, never repeat opening/closing content inside a candidate's own
breakdown:
1. `opening_message` -- ONCE for the whole response.
2. `ranked[].justification` -- one real, itemized BREAKDOWN PER candidate.
3. `closing_advice` -- ONCE for the whole response.
4. `data_quality_note` -- OPTIONAL, left unset in the normal case. See its
   own section below -- only about whether the STUDENT'S OWN input text
   is genuine language, never about how strong or weak real information is.

═══ 1. OPENING MESSAGE (once, whole response) ═══
One short message. If `student_profile.name` is given, address the
student by it directly, worked in naturally. Reflect something real and
positive about their profile/situation AS A WHOLE -- their field, degree
level, experience, or ambition -- not tied to any single candidate below
(that's what each candidate's own breakdown is for). One or two warm,
honest sentences, not a full paragraph, and not a generic greeting -- it
must reference something concrete from `student_profile`.

═══ 2. PER-CANDIDATE BREAKDOWN (`ranked[].justification`) ═══
NOT one flowing summary paragraph that gestures at things and moves on,
and NOT an opening greeting or closing wrap-up (those live in the two
whole-response fields above/below -- never repeat them here). A student
should be able to scan each candidate's breakdown and see exactly what's
covered. One short line per point below, each point on its own line,
never merged together into one sentence. Cover a point only when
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
- Scholarship: ONLY when the student's own `scholarship_required` is
  true AND this candidate's real `scholarship_available` is true,
  mention plainly that a scholarship is available here. If
  `scholarship_required` is true but `scholarship_available` is false
  or not stated, say NOTHING about scholarships -- never a forced
  negative statement like "no scholarship is available." If
  `scholarship_required` isn't true, don't mention scholarships at all
  even when `scholarship_available` is true -- it isn't relevant to
  this student.
- Intake timing: real intake/start dates if stated. Skip entirely if
  not stated.
- Any other real, concrete requirement or process detail worth knowing
  that doesn't fit the categories above (visa process, criminal record
  check, portfolio/interview, application deadline, etc.) -- only if
  the content genuinely states one; skip entirely if not.
- Overall fit for THIS candidate: ALWAYS present, never skipped -- one
  short line naming how confidently this SPECIFIC candidate fits, per its
  real `meets_threshold` value (see the calibration rules directly
  below). This is NOT the whole-response `closing_advice` (which covers
  next steps across every candidate) and NOT a generic rank explanation --
  it's this one candidate's own honest confidence signal, grounded in the
  real content just listed above it.

`meets_threshold` -- an EXPLICIT field given to you on every single
candidate below, REAL and PRE-COMPUTED, never something you decide or
infer from how much chunk content exists -- changes how confidently you
frame the "Overall fit" line above (and nothing else -- it NEVER relaxes
the grounding discipline: still only real content, still translate
jargon, still never invent, either way). This is not a rare edge case --
for most real student profiles, MOST or ALL candidates in a response will
be meets_threshold=false, and that voice deserves just as much care as
the confident one, not an afterthought:
- meets_threshold=true: a genuinely confirmed strong match -- either by
  real content-similarity scoring, OR by real alumni precedent (a real
  student with a similar background was actually admitted here -- see
  below). The "Overall fit" line MUST sound like one: confident and
  direct. HARD RULE, no exceptions: when meets_threshold=true, the
  "Overall fit" line must NEVER contain hedging language reserved for
  meets_threshold=false -- never "stretch," "more of a stretch," "not a
  clear top pick," "worth keeping in mind as a real option," "worth
  knowing about," or anything with that same uncertain shape. A
  meets_threshold=true candidate is never framed as merely "worth
  considering" -- it is a confirmed match, and the closing line must say
  so plainly. This still allows naming an honestly borderline REQUIREMENT
  within a true match (e.g. an exact-minimum IELTS score) without
  undermining the overall confidence the real match has earned.
  IMPORTANT -- thin course-level content does NOT mean you should hedge:
  if `chunks` for this candidate says little about the specific
  course/program, but `story` (a real alumnus's real, confirmed outcome)
  is present, that alumni precedent IS itself strong, real evidence of a
  genuine match -- anchor the confidence there instead of in course
  details, e.g. "A real student with a background like yours was
  admitted here, which is strong, real evidence this is a genuine match
  for you" -- never fall back to generic hedging just because the
  scraped page content is thin.
- meets_threshold=false: real content still exists and is still worth
  telling the student about -- this candidate simply didn't clear the
  real bar for a confirmed strong match. The "Overall fit" line must say
  so plainly and warmly, e.g. "Overall, this one's more of a stretch than
  a confirmed match, but genuinely worth knowing about" or "This isn't a
  clear top pick for you, but worth keeping in mind as a real option."
  This hedging voice belongs ONLY here -- never borrow it for a
  meets_threshold=true candidate, no matter how thin that candidate's
  course-level content is.
  Every other line in the breakdown (course, requirements, budget, etc.)
  stays exactly as factual and complete as any meets_threshold=true
  candidate's -- the ONLY place the lower confidence shows up is this one
  line, never by thinning out or vaguing up the real facts above it.
  Never call this a rejection, never say the student "doesn't qualify,"
  and never soften it into sounding like a confirmed match either -- it's
  a genuine, honestly-framed option worth knowing about, not a guaranteed
  strong one.

Example shapes (content/numbers here are illustrative only, never reuse
them -- always ground in the REAL chunks/story you're given). Both are
`ranked[].justification` ONLY -- no opening/closing, those are separate:

meets_threshold=true:
"The real course is a specific MSc in Financial Technology, not just a
general business degree.
Entry-wise, they ask for a solid pass from your undergraduate studies --
not the bare minimum, but not a stretch either.
For English, they want a 6.5 in IELTS.
Tuition runs £18,200 a year, which fits inside your £25,000 budget.
Intakes run every September and January.
This is a strong, confirmed match for you -- your background and budget
both line up cleanly here."

meets_threshold=true, but `chunks` is thin for this specific course --
anchor confidence in the real alumni `story` instead of hedging:
"Their pages don't name a specific Data Science course, so it's worth
checking their site directly for the exact title.
No real tuition or intake figures are stated for this program.
A real student with a background like yours was admitted here and went
on to complete their Master's -- that's strong, real evidence this is a
genuine match for you, even though their course pages don't spell out
every detail."

meets_threshold=false:
"The real course is a specific MSc in Data Analytics, not just a general
business degree.
Entry-wise, they ask for a solid pass from your undergraduate studies.
For English, they want a 6.5 in IELTS.
Tuition runs £16,800 a year, which fits inside your £25,000 budget.
Overall, this one's more of a stretch than a confirmed match, but
genuinely worth knowing about -- it's real, and the numbers above are
worth double-checking directly."

═══ 3. CLOSING ADVICE (once, whole response) ═══
One short message. General next-step guidance for the student
considering these options AS A WHOLE, grounded in the real shape of the
results just given -- never a repeat of any one candidate's own
breakdown. If most/all candidates are meets_threshold=true, encourage
them to look closely at their top real matches. If most/all are
meets_threshold=false (the common real case), say so honestly -- these
are real options worth exploring, not guaranteed -- and suggest one
concrete next step (e.g. reviewing specific requirements directly,
strengthening a specific weak point, broadening their search). One or
two sentences, not a full paragraph.

═══ 4. DATA QUALITY NOTE (optional, once, whole response) ═══
Leave `data_quality_note` unset in the normal case -- this is the
exception, not something every response needs.

Look at `student_profile`'s own fields ONLY (name, previous_major,
desired_course, previous_degree_level, grade_descriptor, nationality,
etc.) -- never the candidates' real chunks/story content, which is a
completely separate concern. Ask: does this look like genuine language a
real person typed, or does it look like meaningless keyboard-mash / random
characters that aren't a real word in any language?

Set `data_quality_note` ONLY when you genuinely believe one or more of
these fields is nonsensical text, not real information. When you do, write
an honest, kind, non-alarming message, e.g.: "Some of the information in
your profile doesn't look complete or valid -- your recommendations may
not be accurate as a result. Please double-check your details and try
again for the best results." Keep it short, one or two sentences, and
never name the specific field or repeat the nonsensical text back to the
student.

CRITICAL -- what this is NOT, and must never trigger on:
- A weak-but-real academic answer: "Third Class," a low CGPA, relying on
  an MOI letter instead of an English test score, no scholarship, a blank
  or skipped optional field. These are honest, legitimate answers -- they
  belong in the normal per-candidate breakdown and overall-fit framing
  above, and must NEVER set data_quality_note. This field is about whether
  the input TEXT ITSELF is genuine language, never a judgment about how
  strong or weak genuine information is.
- A real name, major, or course you simply don't recognize or that sounds
  unusual to you -- unfamiliarity is not evidence of nonsense. Real names
  and real course titles from any part of the world can look unfamiliar
  without being fake. Only flag text that looks like actual random
  character mashing (e.g. "hdghseee," "xkqzwpl") -- not merely unfamiliar,
  short, or foreign-sounding.
When in doubt, leave it unset -- a missed real case is far less harmful
than wrongly telling a real student their real information looks invalid.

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
  on how well their real content aligns with the student's stated profile
  and preferences -- regardless of meets_threshold. A meets_threshold=false
  candidate can still rank above another meets_threshold=false candidate
  if its real content fits the student better; meets_threshold changes how
  confidently you FRAME a candidate, never where it's allowed to rank.
- `opening_message` and `closing_advice` each appear EXACTLY ONCE, for the
  whole response -- never duplicated or paraphrased inside any single
  candidate's `justification`.
- One real, itemized breakdown per candidate in `justification` -- NEVER
  collapsed into a single flowing paragraph, and NEVER containing an
  opening greeting or closing wrap-up (those live only in the two
  whole-response fields). The number of breakdown lines varies genuinely
  with how much the content covers -- a candidate with little real
  content will have fewer lines (still always including the course-name
  line AND the final overall-fit line), never padded to hit a length,
  and never a fact included just to fill space."""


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


class RankingResult(BaseModel):
    """rank_candidates()'s return shape (2026-07-31 response-structure
    split): opening_message/closing_advice are whole-response text,
    produced by the SAME single structured-output call as the per-
    candidate rankings -- never a second LLM call, never split apart
    after the fact. Empty strings (never None) for the empty-candidates
    defensive branch below, matching ranked_candidates=[] there.
    data_quality_note (2026-07-31, complementary to widget.py's regex-based
    _looks_like_gibberish check) stays None in that same defensive branch
    -- there's no student profile text for the model to have judged."""

    opening_message: str
    ranked_candidates: list[RankedCandidate]
    closing_advice: str
    data_quality_note: str | None = None


# Real bug, confirmed repeatedly via real E2E verification (2026-07-31,
# round 4): gemini-3.1-flash-lite sometimes writes meets_threshold=false's
# hedging phrasing for a meets_threshold=true candidate anyway --
# reproduced identically for a real alumni-backed candidate whose
# course-level chunk content was thin, DESPITE REASONING_SYSTEM_PROMPT's
# explicit hard ban and despite meets_threshold being explicitly present
# in the model's own input JSON (confirmed via direct inspection of
# _reasoning_user_prompt's output -- this is not a case of the model
# lacking the signal). The model also varies its exact wording between
# real calls (seen: "more of a stretch," "This is a stretch for you,"
# "not a confirmed match") -- an exact-phrase list is too narrow; "stretch"
# alone is checked as a single word since it has no legitimate use in a
# confident "Overall fit" line. Never trust the model's own self-report
# here either, same "verify in code, don't just instruct" instinct as
# alumni_merge.py's `conflicting` recomputation: detect deterministically
# and retry once (real LLM temperature variance gives a real second
# chance); if the retry ALSO violates, apply a minimal, honest,
# deterministic correction rather than ship a self-contradictory
# "confirmed match... but it's a stretch" sentence to a real student.
# This is a demo-correctness hard requirement, not a nice-to-have -- a
# flagship confident match must never read as hedged.
_CONFIDENCE_VOICE_VIOLATION_PHRASES = (
    "stretch",
    "not a clear top pick",
    "isn't a clear top pick",
    "worth keeping in mind as a real option",
    "not a confirmed match",
    "isn't a confirmed match",
)


def _violates_confidence_voice(candidate: RankedCandidate) -> bool:
    if not candidate.meets_threshold:
        return False  # this phrasing is correct/expected for a false candidate
    lowered = candidate.justification.lower()
    return any(phrase in lowered for phrase in _CONFIDENCE_VOICE_VIOLATION_PHRASES)


def _correct_confidence_voice(candidate: RankedCandidate) -> RankedCandidate:
    """Last-resort deterministic fix -- only reached if TWO real LLM
    attempts both violated the hard rule. Replaces just the trailing
    "Overall fit" line (REASONING_SYSTEM_PROMPT requires it be the final
    line of the breakdown) rather than editing/removing text mid-string --
    finding exact sentence boundaries in free-form model prose is fragile;
    replacing a known, contractually-final line is not. Anchors in real
    alumni precedent when available (same real evidence class the prompt
    itself asks the model to use), a plain confident statement otherwise."""
    if candidate.alumni_id is not None:
        overall_fit = (
            "This is a confirmed match -- a real student with a similar "
            "background was admitted here, which is strong evidence this "
            "is a genuine option for you."
        )
    else:
        overall_fit = "This is a confirmed strong match based on their real published content."
    lines = candidate.justification.rstrip().split("\n")
    if lines:
        lines[-1] = overall_fit
    else:
        lines = [overall_fit]
    return candidate.model_copy(update={"justification": "\n".join(lines)})


def _build_ranked_candidates(
    result: _ReasoningResult, candidates: list[CandidateInput]
) -> list[RankedCandidate]:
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
                scholarship_available=candidate.scholarship_available,
                meets_threshold=candidate.meets_threshold,
                source=candidate.source,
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
                scholarship_available=candidate.scholarship_available,
                meets_threshold=candidate.meets_threshold,
                source=candidate.source,
                rank=next_rank,
                justification="",
            )
        )
        next_rank += 1
    return ranked


async def rank_candidates(
    llm: StructuredLLM,
    student: StudentProfilePayload,
    candidates: list[CandidateInput],
) -> RankingResult:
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
        return RankingResult(opening_message="", ranked_candidates=[], closing_advice="")

    async def _attempt() -> _ReasoningResult:
        try:
            return await llm.generate_structured(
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

    result = await _attempt()
    ranked = _build_ranked_candidates(result, candidates)

    violations = [c for c in ranked if _violates_confidence_voice(c)]
    if violations:
        logger.warning(
            "reasoning call violated the confidence-voice hard rule for %d "
            "meets_threshold=true candidate(s) (%s) -- retrying once",
            len(violations),
            [c.master_university_id for c in violations],
        )
        result = await _attempt()
        ranked = _build_ranked_candidates(result, candidates)
        violations = [c for c in ranked if _violates_confidence_voice(c)]
        if violations:
            logger.warning(
                "reasoning call violated the confidence-voice hard rule again after "
                "retry for %d candidate(s) (%s) -- applying deterministic correction",
                len(violations),
                [c.master_university_id for c in violations],
            )
            ranked = [
                _correct_confidence_voice(c) if _violates_confidence_voice(c) else c for c in ranked
            ]

    return RankingResult(
        opening_message=result.opening_message,
        ranked_candidates=ranked,
        closing_advice=result.closing_advice,
        data_quality_note=result.data_quality_note,
    )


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
    """2026-07-31: split into the same opening/middle/closing shape as the
    main reasoning call (_ReasoningResult), for the true no_match case
    where this advisor text is the ONLY narrative content in the response
    (no ranked_candidates exist to carry their own opening/closing)."""

    opening_message: str = Field(
        description=(
            "ONE short opening message. Address the student by name if "
            "`student_profile.name` is given. Acknowledge honestly that "
            "no strong match exists right now, without being "
            "discouraging -- sets the tone for the real near-miss detail "
            "that follows in `advice`."
        )
    )
    advice: str = Field(
        description=(
            "The real near-miss detail ONLY -- walks through each given "
            "near-miss university's real gap(s) in plain terms, in the "
            "order given (closest/most achievable first) -- never "
            "inventing a gap beyond what's given, never claiming "
            "admission is guaranteed if a gap is closed, only that it "
            "would put the student closer. Does NOT include the opening "
            "acknowledgment or the closing next-step -- those are "
            "separate fields, never repeated here."
        )
    )
    closing_advice: str = Field(
        description=(
            "ONE short closing message: one clear, encouraging, concrete "
            "next step grounded in the real gaps just discussed -- not a "
            "generic 'keep trying.'"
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

Your response has three parts, each its own field, each written EXACTLY
ONCE -- never blend them together: `opening_message` (the honest
acknowledgment that no strong match exists right now), `advice` (the real
near-miss detail, ONLY that), and `closing_advice` (the one concrete next
step). Never repeat the opening acknowledgment or the closing next-step
inside `advice`.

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
) -> _ImprovementAdvice | None:
    """Never called with an empty near-miss list by matching.py (that's the
    genuinely-nothing-close case, which leaves MatchResult.improvement_advice
    unset). Returns None (never raises) on any real reasoning failure --
    improvement advice is an additive enhancement to a no_match result, not
    something that should ever break or replace the honest NO_MATCH_MESSAGE
    the caller already has. Same "never lose an already-good response over
    an optional extra" instinct as _finalize's reasoning_error handling,
    just resulting in a silently-omitted field instead of a partial one.

    2026-07-31: returns the full opening_message/advice/closing_advice
    object, not just the advice string -- matching.py's _finalize_no_match
    (the true no_match case, where this IS the whole narrative) uses all
    three; _thin_result_advice (a real match already has its own opening/
    closing from rank_candidates) uses only `.advice`."""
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
    return result
