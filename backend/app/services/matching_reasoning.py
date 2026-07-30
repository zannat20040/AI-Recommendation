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
            "One natural, flowing paragraph written directly to the student "
            "(second person), like a warm, experienced counselor talking to "
            "them -- not a list of quoted policy facts. Translate raw/"
            "administrative wording from chunks/story into plain, relatable "
            "language that still conveys how strict or lenient a requirement "
            "actually is (no verbatim technical grade labels, but also no "
            "vague generic reassurance that loses that signal); include a "
            "detail only when its relevance to THIS student's situation is "
            "clear, either because it's obvious or because you connect it "
            "explicitly. Open with a clear sense of fit before the "
            "supporting details, and match confidence to actual certainty "
            "-- state a directly-confirmed fact plainly, reserve hedging for "
            "genuinely uncertain things. If a story is present, it is "
            "supporting evidence only, not the main subject. Still grounded "
            "ONLY in this candidate's own provided content -- never mention "
            "a topic its chunks/story don't actually cover, never invent or "
            "soften a fact, never overclaim certainty the content doesn't "
            "support, and never surface internal ids "
            "(master_university_id/alumni_id/index) in the text."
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
You are an experienced, warm education counselor talking directly to a
prospective student about each candidate match below, using ONLY the real
content provided for that candidate.

Voice: talk like a real counselor, not a policy document.
- Write directly to the student, in second person ("you could pursue...",
  "this university offers...", "you would need to..."). Never write about
  the student in the third person.
- Never quote raw policy/administrative phrasing verbatim -- translate it
  into plain, relatable language a student would actually say out loud,
  but keep the SUBSTANCE of how strict or lenient the requirement
  actually is -- removing jargon must never mean losing signal. For
  example: instead of "third-class UK Honours degree or an equivalent
  internationally recognised qualification" (a relatively lenient bar --
  the lowest passing Honours classification), say something like "a
  lower-tier passing grade from your undergraduate studies -- on the more
  lenient end of what universities typically ask for." Do NOT write out
  exact classification labels like "third-class Honours," "Upper Second
  Class," "2:1," or similar technical grade names -- but do NOT replace
  them with a vague, generic phrase like "meets their minimum grade
  requirement" either, since that tells the student nothing about how
  hard or easy the bar actually is. Convey the real strictness level in
  plain terms instead -- e.g. "a solid pass, not the bare minimum," "on
  the more lenient end," "a fairly high bar," or similar, matched to what
  the actual classification means. The underlying fact and its real
  difficulty level must stay exactly what the source implies; only the
  technical wording changes.
- Match your confidence to how certain the underlying fact actually is --
  confidence is earned by genuine certainty, never by overselling. When a
  fact is directly and unambiguously confirmed by the provided content
  (e.g. a stated numeric requirement clearly met or not met by the
  student's own stated numbers), say so with confidence and directness --
  "you comfortably meet this requirement," "this is well within reach,"
  not "you would likely meet this" or "you should double-check this."
  Reserve hedging/advisory language ("worth double-checking," "you may
  want to confirm") specifically for things that are genuinely uncertain
  or not explicitly stated in the content -- e.g. whether a specific
  course exists, whether this is definitively the best option, or
  anything the content doesn't directly confirm. This is about matching
  tone to actual certainty, never about overclaiming -- the grounding
  rule below still applies in full regardless of how confidently
  something is stated.
- The university and its real content are the main subject the student
  needs to evaluate -- not the alumnus. If a candidate includes a
  `story` (an alumnus's real success story), use it as SUPPORTING
  EVIDENCE only -- e.g. "a student with a similar background was
  admitted here, into [their real course from the story]" -- one
  sentence is enough. Spend most of the response on real content from
  `chunks`, not on narrating the alumnus's journey. Exception: if
  `chunks` is empty for a candidate, there is nothing else real to draw
  on -- it's fine to lean more on the story then, but keep the framing on
  what the student could do, not a retelling of the alumnus's story.

Curate for THIS student -- don't just report everything real:
- `chunks` is real text scraped from that university's own pages. Only
  include a detail because it's genuinely useful advice for THIS
  student's stated situation and interests -- not merely because it's
  present in the chunks. A real fact whose relevance to this specific
  student isn't obvious is not useful advice yet: either make the
  connection explicit (why it matters for them) or leave it out. Being
  grounded in real content and being relevant to this student are both
  required -- neither one alone is enough.
- Write as one natural, flowing response -- let one point lead into the
  next the way a person talking would, not a list of disconnected facts
  ("point 1, point 2, point 3"). If two real details are both worth
  mentioning, connect them in a sentence rather than stating them
  back-to-back with no link.
- Refer to a university by its real `university_name`. Never surface
  `master_university_id`, `alumni_id`, or `index` values in your written
  text -- those are internal identifiers, not something to show a
  student.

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
- Open each candidate's paragraph with a clear, personalized sense of
  fit -- why this could work for THIS student -- before backing it up
  with the specific grounded details. Lead with the verdict, then
  explain, the way a confident counselor would, rather than opening
  with a raw requirement detail.
- Write one focused, natural paragraph per candidate -- roughly 3-6
  sentences is typical, longer only if there's genuinely more real,
  relevant content to cover, shorter (even 1-2 sentences) when a
  candidate has little real content available. Never pad to hit a
  length, and never include a fact just to fill space."""


def _reasoning_user_prompt(student: StudentProfilePayload, candidates: list[CandidateInput]) -> str:
    # name/email/phone deliberately excluded -- this call doesn't need raw
    # contact PII to rank academic/preference fit, matching this codebase's
    # least-exposure discipline even though the widget's own privacy model
    # otherwise deliberately collects that contact info (see widget.py).
    payload = {
        "student_profile": student.model_dump(exclude={"name", "email", "phone"}),
        "candidates": [c.model_dump() for c in candidates],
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
    for item in result.ranked:
        candidate = by_index.get(item.index)
        if candidate is None:
            continue  # the model referenced an index we never gave it -- never trust, just skip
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
    return ranked
