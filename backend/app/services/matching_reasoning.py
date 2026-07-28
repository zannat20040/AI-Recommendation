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


_SELECT_CHUNKS_BY_IDS = text("""
    SELECT chunk_id, master_university_id, data_type, raw_chunked_data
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
    story: str | None = None  # None for a university-fallback-only candidate
    chunks: list[str] = Field(default_factory=list)  # raw_chunked_data text; empty is valid


class _RankedIndex(BaseModel):
    index: int
    rank: int = Field(
        description="1 = best fit, ascending -- rank every candidate given, do not add or omit any"
    )
    justification: str = Field(
        description=(
            "1-3 plain-language sentences, grounded ONLY in this candidate's own "
            "provided story/chunk content. Never claim subject, course, or intake "
            "relevance unless that content explicitly states it -- the student's "
            "stated preferences are context, not evidence this candidate offers them."
        )
    )


class _ReasoningResult(BaseModel):
    ranked: list[_RankedIndex]


class RankedCandidate(BaseModel):
    alumni_id: str | None = None
    master_university_id: str
    rank: int
    justification: str


REASONING_SYSTEM_PROMPT = """\
You are helping rank university/alumni-precedent matches for a prospective
student, using ONLY the real content provided for each candidate below.

Rules:
- Rank every candidate provided, from best fit (rank 1) to least, based on
  how well their story and/or university content aligns with the student's
  stated profile and preferences.
- Reference a candidate by its `index` field only -- never invent or
  restate an alumni id or university id yourself.
- Only mention subject, course, or intake relevance if it is EXPLICITLY
  stated in that candidate's own story or chunk content below. Do not
  assume or infer relevance from the student's stated preferences alone --
  a stated preference is not evidence the candidate actually offers it.
- Keep each justification to 1-3 plain-language sentences.
- Never invent a name, contact detail, or any fact not present in the
  provided content."""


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
                rank=item.rank,
                justification=item.justification,
            )
        )
    ranked.sort(key=lambda r: r.rank)
    return ranked
