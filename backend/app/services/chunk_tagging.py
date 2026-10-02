"""Sprint 8 Part B: per-chunk program classification (docs/roadmap.md).

Tags each chunk with the specific program(s)/degree(s) it names -- free
text, no controlled vocabulary (unlike country names via pycountry, there
is no equivalent closed list a program name could be validated against; new
programs appear per-university with no fixed global set). An empty list is
a valid, common result: general/university-wide content (how to apply,
accommodation, fees not tied to one program) names no specific program and
must never be forced into one.

Classification runs below page granularity (mirroring alumni_extraction.py's
one-call-per-document pattern, just one call per CHUNK here), since a single
scraped page can mix general and program-specific content across its own
chunks.

Failure handling deliberately fails open, not closed: a classification
failure (rate limit exhausted, malformed output) falls back to an empty tag
list rather than blocking the scrape/chunk-insert pipeline. An untagged
chunk is already the normal, common case (matching.py never penalizes an
untagged chunk in its re-rank step) -- it is a safe default, not data loss.

classify_chunk_programs_batch (2026-10, real fix for "scraping a PDF-heavy
university takes 10-20+ minutes") tags several chunks in ONE LLM call
instead of one call per chunk -- a PDF prospectus routinely produces
50-150+ chunks, and the shared Gemini rate limiter (app/services/
llm_rate_limiter.py) paces calls deliberately slowly to stay under real
quota, so cutting the NUMBER of calls needed is the only lever that doesn't
touch the rate limit itself or need more API keys. Batching risks the model
miscounting/merging/splitting chunks in its response, silently misaligning
tags to the wrong chunk -- classify_chunk_programs_batch treats a result
count that doesn't match the input count as a hard signal to distrust the
whole batch, falling back to classifying each of its chunks individually
(classify_chunk_programs_or_empty) rather than risk a silent misalignment.
"""

import asyncio
import logging

from pydantic import BaseModel, Field

from app.services.llm import LLMOutputError, LLMRateLimitError, StructuredLLM

logger = logging.getLogger(__name__)

# Generous vs. chunking.py's DEFAULT_CHUNK_CHARS=2000 ceiling -- a chunk is
# never actually this long, this just avoids silently truncating if that
# ceiling ever changes.
MAX_CHUNK_TAGGING_CHARS = 4_000


class ChunkProgramTags(BaseModel):
    detected_program_tags: list[str] = Field(
        default_factory=list,
        description=(
            "Every specific program/degree this chunk discusses by name (e.g. "
            "'MSc Data Science', 'MBA', 'BEng Civil Engineering'). Empty list if "
            "the chunk is general/university-wide content not tied to one "
            "specific program (how to apply, accommodation, visa guidance, "
            "fees that apply university-wide, etc.) -- do not force a program "
            "guess onto general content just because a program name appears "
            "incidentally (e.g. in a navigation breadcrumb or an unrelated "
            "example elsewhere on the page)."
        ),
    )


CHUNK_PROGRAM_TAGGING_SYSTEM_PROMPT = """\
You classify a single chunk of scraped/uploaded university content by which \
specific academic program(s) it discusses.

Rules:
- List a program only when the chunk's own content is actually ABOUT that \
program -- its admission requirements, fees, curriculum, modules, or similar \
program-specific detail. A passing mention (e.g. a link label, a breadcrumb, \
an unrelated example in a FAQ) does not count.
- A chunk can name more than one program if it genuinely discusses several \
(e.g. a comparison table of postgraduate business programs) -- list every \
one, not just the first.
- Most content is general and belongs to no specific program: how to apply, \
accommodation, visa/immigration guidance, scholarships not tied to one \
program, general FAQs, contact information. Leave the list EMPTY for these \
-- an empty list is the normal, expected result for most chunks, not a \
fallback for uncertainty.
- Use the program name exactly as the chunk states it (e.g. "MSc Data \
Science", "Master of Business Administration") -- do not abbreviate, \
expand, or normalize it yourself."""


async def classify_chunk_programs(llm: StructuredLLM, chunk_text: str) -> ChunkProgramTags:
    return await llm.generate_structured(
        system=CHUNK_PROGRAM_TAGGING_SYSTEM_PROMPT,
        user=chunk_text[:MAX_CHUNK_TAGGING_CHARS],
        schema=ChunkProgramTags,
    )


async def classify_chunk_programs_or_empty(llm: StructuredLLM, chunk_text: str) -> list[str]:
    """classify_chunk_programs, but a failure degrades to "no tags" instead of
    propagating -- see the module docstring for why that's a safe default."""
    try:
        result = await classify_chunk_programs(llm, chunk_text)
    except (LLMRateLimitError, LLMOutputError) as exc:
        logger.warning(
            "chunk program classification failed (%s) -- tagging as untagged/general",
            exc,
            exc_info=True,
        )
        return []
    return result.detected_program_tags


class ChunkProgramTagsBatch(BaseModel):
    results: list[ChunkProgramTags] = Field(
        description=(
            "Exactly one entry per input chunk, in the SAME ORDER they were "
            "given -- never merge two chunks into one entry, never split one "
            "chunk across two entries, never omit a chunk even if it has no "
            "programs (give it an empty detected_program_tags list instead)."
        )
    )


# 8 chunks/call: cuts real LLM-call volume (and therefore real scrape wall-
# clock time, see module docstring) by ~8x without materially risking the
# model losing track of which result belongs to which chunk -- each chunk is
# already capped at MAX_CHUNK_TAGGING_CHARS, so 8 of them is still a modest
# prompt size for a model this size, and classify_chunk_programs_batch's own
# count-mismatch fallback catches it if the model ever does lose track.
CHUNK_TAGGING_BATCH_SIZE = 8

CHUNK_PROGRAM_TAGGING_BATCH_SYSTEM_PROMPT = CHUNK_PROGRAM_TAGGING_SYSTEM_PROMPT + """

You will be given several chunks at once, each one introduced by its own \
"--- CHUNK N OF M ---" marker. Classify EACH chunk independently using the \
exact same rules above -- one chunk's content must never influence another \
chunk's result, even though they came from the same page or document. \
Return exactly M results, one per chunk, in the same order the chunks were \
given."""


def _format_chunk_batch(chunk_texts: list[str]) -> str:
    total = len(chunk_texts)
    return "\n\n".join(
        f"--- CHUNK {i + 1} OF {total} ---\n{text[:MAX_CHUNK_TAGGING_CHARS]}"
        for i, text in enumerate(chunk_texts)
    )


async def classify_chunk_programs_batch(
    llm: StructuredLLM, chunk_texts: list[str]
) -> list[list[str]]:
    """Tags every chunk in `chunk_texts` with ONE LLM call instead of one
    call per chunk -- see the module docstring for why this is the real
    lever for scrape speed. Always returns exactly len(chunk_texts) lists,
    in input order, same contract as calling classify_chunk_programs_or_empty
    once per chunk -- callers never need to know batching happened.

    Fails open at two different levels, matching classify_chunk_programs_or_
    empty's own posture: a known transient LLM failure (rate limit/bad
    output) tags the WHOLE batch as untagged rather than retrying chunk by
    chunk (retrying is already handled one layer down, inside `llm` itself,
    by RetryingStructuredLLM); a result-count mismatch (the model didn't
    return exactly one result per chunk) falls back to classifying every
    chunk in this batch individually instead, since that's the only way to
    be sure which result belongs to which chunk once the count itself is
    wrong."""
    if not chunk_texts:
        return []
    if len(chunk_texts) == 1:
        return [await classify_chunk_programs_or_empty(llm, chunk_texts[0])]
    try:
        batch_result = await llm.generate_structured(
            system=CHUNK_PROGRAM_TAGGING_BATCH_SYSTEM_PROMPT,
            user=_format_chunk_batch(chunk_texts),
            schema=ChunkProgramTagsBatch,
        )
    except (LLMRateLimitError, LLMOutputError) as exc:
        logger.warning(
            "batch chunk classification failed for %d chunks (%s) -- "
            "tagging the whole batch as untagged/general",
            len(chunk_texts),
            exc,
            exc_info=True,
        )
        return [[] for _ in chunk_texts]
    if len(batch_result.results) != len(chunk_texts):
        logger.warning(
            "batch chunk classification returned %d results for %d chunks -- "
            "falling back to classifying this batch one chunk at a time",
            len(batch_result.results),
            len(chunk_texts),
        )
        return await asyncio.gather(
            *(classify_chunk_programs_or_empty(llm, text) for text in chunk_texts)
        )
    return [r.detected_program_tags for r in batch_result.results]
