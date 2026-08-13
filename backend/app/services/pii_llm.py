"""LLM-based supplement to pii.py's deterministic (regex) name detection --
catches a name mentioned in phrasing none of pii.py's four anchored
patterns (header/relation-pair/signature/certificate-sentence) cover, e.g.
a reference letter phrased "this letter refers to X employment..." rather
than "certify that X" or "awarded to X".
"""

from pydantic import BaseModel, Field

from app.services.llm import StructuredLLM

# Measured, not guessed: querying length(redacted_text) across every
# alumni_staging document processed this session (40 documents -- letters,
# CVs, certificates, transcripts, SOPs) gave min 0, median 961, mean 1927,
# max 10,949 chars (a research proposal .docx). This is redacted_text, not
# raw text (raw text is never persisted, by design) -- redaction only
# shortens/holds steady (names/emails/phones become short placeholders), so
# it's a fair, slightly-conservative proxy for raw length. 25,000 is ~2.3x
# that observed max, not a model-context-limit calculation.
MAX_NAME_DETECTION_CHARS = 25_000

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
    this function only detects, it never redacts."""
    result = await llm.generate_structured(
        system=_NAME_DETECTION_SYSTEM_PROMPT,
        user=raw_text[:MAX_NAME_DETECTION_CHARS],
        schema=DetectedNames,
    )
    return result.names
