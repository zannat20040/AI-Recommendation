"""Sprint 8 Part B: per-chunk program classification (docs/roadmap.md).

Tags each chunk with the specific program(s)/degree(s) it names -- free
text, no controlled vocabulary (unlike country names via pycountry, there
is no equivalent closed list a program name could be validated against; new
programs appear per-university with no fixed global set). An empty list is
a valid, common result: general/university-wide content (how to apply,
accommodation, fees not tied to one program) names no specific program and
must never be forced into one.

One LLM call per chunk, mirroring alumni_extraction.py's extract_profile
pattern (one call per document there; one call per CHUNK here, since a
single scraped page can mix general and program-specific content across its
own chunks -- classification genuinely needs to run below page granularity).

Failure handling deliberately fails open, not closed: a classification
failure (rate limit exhausted, malformed output) falls back to an empty tag
list rather than blocking the scrape/chunk-insert pipeline. An untagged
chunk is already the normal, common case (matching.py never penalizes an
untagged chunk in its re-rank step) -- it is a safe default, not data loss.
"""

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
