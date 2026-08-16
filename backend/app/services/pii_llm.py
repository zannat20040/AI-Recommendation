"""LLM-based supplement to pii.py's deterministic (regex) name detection --
catches a name mentioned in phrasing none of pii.py's four anchored
patterns (header/relation-pair/signature/certificate-sentence) cover, e.g.
a reference letter phrased "this letter refers to X employment..." rather
than "certify that X" or "awarded to X".
"""

import logging

from pydantic import BaseModel, Field

from app.services.llm import StructuredLLM

logger = logging.getLogger(__name__)

# 2026-08-16: replaces a single call truncated at 25,000 chars (real-
# confirmed gap -- a name mentioned only in unanchored, mid-paragraph
# phrasing, the exact case this LLM supplement exists for per this
# module's own docstring, was silently never seen by this call at all
# past that cutoff). Chunking runs N overlapping calls instead, covering
# the WHOLE document regardless of length -- real documents measured this
# session (61 alumni_staging rows) top out at 10,949 chars, so in
# practice almost every document is still exactly one chunk/one call;
# this only changes behavior for a document larger than CHUNK_SIZE.
CHUNK_SIZE = 20_000
# Generous vs. the longest plausible name (_NAME_SHAPE in pii.py caps at 4
# tokens, each at most a few dozen chars) -- guarantees a name straddling a
# hard chunk boundary still appears fully intact within at least one
# chunk's overlap region, in either direction.
CHUNK_OVERLAP = 500

_NAME_DETECTION_SYSTEM_PROMPT = """\
You find every person's name mentioned anywhere in a document, regardless of
their role: the document's subject/applicant, a recommender or referee who
signs it, a parent/guardian named in a relationship line, or anyone else
named in passing.

Rules:
- Report a name for EVERY real person mentioned, no matter how the document
  introduces them -- "this letter refers to X", "X was employed by...", "I
  am writing on behalf of X", a signature line, a relationship line, etc.
  Do not require a specific phrasing pattern; read for meaning.
- Copy each name EXACTLY as it appears in the text: same spelling, spacing,
  and capitalization. Never correct apparent OCR errors, never normalize,
  never add or drop a name part.
- Do NOT report organization names, place names, job titles, or document
  titles, even when they are capitalized and shaped like a name.
- Return an empty list if no person's name is stated anywhere."""


class DetectedNames(BaseModel):
    """LLM output for detect_names_llm() -- exact substrings only, never
    offsets/spans and never redacted text. redact_pii()'s scrub_name() still
    does the actual find-and-replace against these strings, so a name here
    that doesn't literally appear in the source text (paraphrased,
    normalized, or missing a token the model dropped) will silently fail to
    match there -- this function only supplies candidates, it never mutates
    anything itself."""

    names: list[str] = Field(
        default_factory=list,
        description=(
            "Every person's name mentioned in the text, copied EXACTLY as it "
            "appears -- not corrected, normalized, or reformatted."
        ),
    )


def _chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Overlapping windows covering the whole text, not a truncation.
    Returns [text] unchanged when it already fits in one chunk -- the
    common case for every real document measured so far. A name
    straddling a hard chunk_size boundary still appears fully intact
    within at least one chunk, because each new chunk starts `overlap`
    chars before the previous one ended."""
    if len(text) <= chunk_size:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        chunks.append(text[start:end])
        if end == len(text):
            break
        start += chunk_size - overlap
    return chunks


async def detect_names_llm(llm: StructuredLLM, raw_text: str) -> list[str]:
    """LLM-based supplement to detect_names()'s regex patterns -- catches a
    name mentioned in phrasing none of the four anchored patterns
    (header/relation-pair/signature/certificate-sentence) cover, e.g. a
    reference letter phrased "this letter refers to X employment..." rather
    than "certify that X" or "awarded to X". Takes the RAW, pre-redaction
    text (there's no other way to find a name in it) -- callers are
    responsible for never persisting this raw text, only the result of
    redact_pii() run afterward. Callers must run the returned names through
    the SAME scrub_name() substitution logic used for regex-detected names;
    this function only detects, it never redacts.

    Runs one call per overlapping chunk (_chunk_text) rather than a single
    truncated call, so a document of any length is fully covered -- see
    this module's own CHUNK_SIZE/CHUNK_OVERLAP comments. No offset tracking
    is needed: this function returns exact name STRINGS, never spans, and
    redact_pii()'s scrub_name() matches each one globally against the real
    document text regardless of which chunk found it -- so chunk results
    are just flattened into one list. A name detected twice (e.g. sitting
    in the overlap region shared by two adjacent chunks) becomes a
    duplicate string in that list; the caller's own dedupe_names() call
    (already required before scrubbing, same as today) collapses it, no
    extra dedup logic needed here.

    One chunk's LLM call failing (rate limit, timeout, provider error)
    does NOT discard every other chunk's results -- logged and skipped,
    same per-unit-failure-isolation discipline as this module's own
    caller (_stage_documents() falls back one FILE to regex-only on
    failure, never the whole batch); here it's one chunk of one file,
    never the whole file's LLM detection."""
    chunks = _chunk_text(raw_text)
    names: list[str] = []
    for index, chunk in enumerate(chunks):
        start = index * (CHUNK_SIZE - CHUNK_OVERLAP)
        end = min(start + len(chunk), len(raw_text))
        try:
            result = await llm.generate_structured(
                system=_NAME_DETECTION_SYSTEM_PROMPT,
                user=chunk,
                schema=DetectedNames,
            )
        except Exception as exc:
            logger.warning(
                "LLM name detection failed for chunk %d/%d (chars %d-%d of %d); "
                "keeping results from other chunks -- a name stated only in this "
                "range will not be caught by this pass: %s",
                index + 1,
                len(chunks),
                start,
                end,
                len(raw_text),
                exc,
            )
            continue
        names.extend(result.names)
    return names
