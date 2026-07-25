"""Deterministic PII stripping — pass 1 of the alumni pipeline.

This runs BEFORE any LLM call, in memory, and only the redacted text is ever
persisted (roadmap Sprint 5: "deterministic (regex + NER), before any LLM
call, not instead of one"). The hard requirement: no name, email, or phone
number survives into anything stored — including THIRD-PARTY names (a
recommender who signs a letter, a guardian named in a "D/O"/"S/O" line), not
just the primary applicant's own name.

What it catches, deterministically:
- emails, phone numbers, URLs with personal handles (linkedin/github/…)
- labeled identity lines ("Name: …", "Address: …", "Date of Birth: …",
  "Passport: …", "Recommender's Name: …") — the value is redacted, the
  label kept; the DOB label also matches with no separator at all (tabular
  layouts like "D.O.B  12 March 1998" with no colon)
- relationship-indicator name pairs: "<Name> D/O <Name>" / "S/O" / "W/O" /
  "daughter of" / "son of" / "wife of" — both names are redacted, not just
  the one that happens to also be the document's header name; a standalone
  line where the connector itself starts the line ("D/O Abdul Karim", no
  applicant name repeated on that line) also catches the one name present
- a recommender/referee's own name in a signature block (a closing
  salutation like "Sincerely," followed by their name on the next line)
- the document's header name (a resume's first line is almost always the
  candidate's name) — and then EVERY later occurrence of that detected name,
  in any casing, including each name token on its own AND no-space variants
  (PDF text extraction sometimes drops the space between visually-separated
  words — a known positioning/kerning artifact, not just a hypothetical).
  Skipped when that first line is a certificate/transcript title ("CERTIFICATE
  OF ACHIEVEMENT") — shaped exactly like a name, but isn't one.
- a certificate/transcript recipient's name stated inline in a sentence
  ("This is to certify that <Name>", "<document> awarded to <Name>") rather
  than as its own header or signature line

Every name detected by ANY of the above (header, relation-pair, signature,
certificate-sentence) goes through the same full scrub: exact phrase,
individual tokens (>=3 chars), adjacent-pair concatenation, and full
concatenation — this is the NER-lite step; a spaCy NER pass can be added
behind the same function without changing callers.

Detection is deliberately split from redaction (detect_names() vs.
redact_pii()) so a CALLER can share names across an entire batch: a
document's header/signature/D-O signals only ever look at that ONE
document's text, but a name is often anchored in one document (a CV's
header) and only appears unanchored, mid-paragraph, in a sibling document
in the same batch (a recommendation letter that opens "To Whom It May
Concern," and never states the applicant's name as its own header).
Callers processing a batch should call detect_names() on every document
FIRST, before redacting any single one, then pass the combined list as
redact_pii(text, extra_names=...) for each document — see
app/services/alumni.py's _stage_documents() for the batch-wide orchestration
this module has no visibility into on its own.

scan_pii() is the exit guard: it re-checks any text that is about to be
stored (confirmed profile fields, the generated success story) and callers
must refuse to store on a hit.
"""

import re

from pydantic import BaseModel, Field

from app.services.llm import StructuredLLM

REDACTED_EMAIL = "[EMAIL]"
REDACTED_PHONE = "[PHONE]"
REDACTED_URL = "[URL]"
REDACTED_NAME = "[NAME]"
REDACTED_VALUE = "[REDACTED]"

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# international-ish phone numbers: optional +country, separators, 8+ digits total
_PHONE = re.compile(r"(?<![\d./-])(?:\+?\d[\d\s().-]{7,}\d)(?![\d.])")
_PERSONAL_URL = re.compile(
    r"(?:https?://)?(?:www\.)?(?:linkedin\.com|github\.com|facebook\.com|twitter\.com|x\.com)"
    r"/[^\s,;]+",
    re.IGNORECASE,
)

# "DOB" / "D.O.B" / "D.O.B." / "D O B" -- documents vary the punctuation and
# spacing; shared between the labeled-line pattern and the no-separator one.
_DOB_LABEL = r"date\s+of\s+birth|d\.?\s*o\.?\s*b\.?"
# numeric ("12/03/1998", "1998-03-12") or textual ("12 March 1998") dates
_DATE_VALUE = (
    r"\d{1,2}(?:st|nd|rd|th)?[/\-.\s]+[A-Za-z]{3,9}[/\-.\s]+\d{2,4}"
    r"|\d{1,4}[/\-.]\d{1,2}[/\-.]\d{1,4}"
)

# "Name: John Doe" / "Full Name - John Doe" / "Address: …" — label kept, value redacted
_LABELED_LINE = re.compile(
    r"^(\s*(?:full\s+)?(?:name|address|phone|mobile|email|e-mail|" + _DOB_LABEL + r"|"
    r"passport(?:\s+(?:no|number))?|father'?s\s+name|mother'?s\s+name|"
    r"guardian'?s\s+name|recommender'?s?\s+name|referee'?s?\s+name)\s*[:\-]\s*)(.+)$",
    re.IGNORECASE | re.MULTILINE,
)
# tabular/form layouts often have no colon at all: "D.O.B  12 March 1998" —
# anchor on the label + a value that actually LOOKS like a date, rather than
# accepting arbitrary following text (which a colon-less generic label
# pattern would risk swallowing).
_DOB_NO_SEP = re.compile(
    rf"\b((?:{_DOB_LABEL})\b\s*[:\-]?\s+)({_DATE_VALUE})",
    re.IGNORECASE,
)

# a certificate/transcript title line ("CERTIFICATE OF ACHIEVEMENT",
# "TRANSCRIPT OF RECORDS") is often shaped exactly like a name (2-4
# capitalized tokens) -- checked BEFORE the header-name heuristic so a
# document's own title is never mistaken for the candidate's name.
_DOCUMENT_TITLE_LINE = re.compile(
    r"\b(certificate|transcript|diploma|degree|mark\s*sheet|grade\s+report|"
    r"academic\s+record|statement\s+of\s+(?:results?|marks?|grades?)|"
    r"provisional\s+(?:certificate|statement))\b",
    re.IGNORECASE,
)

# a resume header name / signature name: 2-4 capitalized alphabetic tokens.
# Tokens are joined by space/tab ONLY (never \s, which also matches
# newlines) -- _RELATION_NAME_PAIR runs over the whole multi-line text with
# finditer(), not line-by-line, so an unbounded \s+ would let a "name" span
# across a line break and swallow unrelated lines when it's later redacted.
_NAME_SHAPE = r"[A-Z][a-zA-Z'’.-]+(?:[ \t]+[A-Z][a-zA-Z'’.-]+){1,3}"
_HEADER_NAME = re.compile(rf"^{_NAME_SHAPE}$")
_NAME_TOKEN_MIN_CHARS = 3  # skip initials like "M." when scrubbing name tokens

# "<Name> D/O <Name>" / S/O / W/O / "daughter of" / "son of" / "wife of" --
# common on South Asian passports, permits, and certificates. Both names are
# PII: the one before the connector is often the same as the header name,
# but the one AFTER it (the parent/guardian) is a name the header-detection
# has no way to ever see on its own.
#
# The connector needs to match case-insensitively ("d/o" as well as "D/O"),
# but the whole pattern must NOT be compiled with re.IGNORECASE: that would
# also apply to _NAME_SHAPE's [A-Z] checks embedded in this pattern, making
# them match lowercase letters too and silently defeating the entire
# capitalization signal that makes _NAME_SHAPE a usable name detector in the
# first place -- confirmed against real data, where it swallowed surrounding
# lowercase words ("that", "whom") into the captured "name". Scope the
# case-insensitivity to just the connector with an inline (?i:...) group.
_RELATION_CONNECTOR = r"(?i:D/O|S/O|W/O|daughter\s+of|son\s+of|wife\s+of|husband\s+of)"
_RELATION_NAME_PAIR = re.compile(rf"({_NAME_SHAPE})\s*{_RELATION_CONNECTOR}\s*({_NAME_SHAPE})")
# a certificate/permit line sometimes states the relation on its OWN line,
# without repeating the applicant's name that a header/signature signal
# already anchors elsewhere (e.g. a standalone "D/O Abdul Karim" line) --
# _RELATION_NAME_PAIR above requires a name BEFORE the connector, so it
# never fires for this shape; anchor on the connector starting the line
# instead, capturing only the one name that follows it.
_RELATION_CONNECTOR_LINE_START = re.compile(
    rf"^\s*{_RELATION_CONNECTOR}\s+({_NAME_SHAPE})", re.MULTILINE
)

# a recommender/referee typically signs their own name right after a
# closing salutation -- this is the standard letter-closing convention.
_CLOSING_SALUTATION = re.compile(
    r"^\s*(?:sincerely|regards|best\s+regards|kind\s+regards|warm\s+regards|"
    r"yours\s+sincerely|yours\s+faithfully|respectfully|with\s+regards)\s*,?\s*$",
    re.IGNORECASE,
)
_TITLED_NAME_LINE = re.compile(
    rf"^\s*(?:Dr\.?|Mr\.?|Mrs\.?|Ms\.?|Prof\.?|Professor)?\s*({_NAME_SHAPE})\s*$"
)

# a certificate/transcript typically states the recipient's name inline in
# a sentence rather than as its own header or signature line -- "This is to
# certify that <Name>", "<document> is awarded to <Name>", etc. Case-
# insensitivity is scoped to the connector phrase only, same reasoning as
# _RELATION_CONNECTOR: applying it to the whole pattern would defeat
# _NAME_SHAPE's [A-Z] signal.
_CERTIFICATE_NAME_CONNECTOR = r"(?i:certify\s+that|awarded\s+to|presented\s+to|granted\s+to)"
_CERTIFICATE_NAME_PHRASE = re.compile(
    rf"{_CERTIFICATE_NAME_CONNECTOR}\s+(?:Mr\.?|Mrs\.?|Ms\.?|Dr\.?)?\s*({_NAME_SHAPE})"
)


class RedactionResult(BaseModel):
    text: str
    redactions: int


def _detect_header_name(text: str) -> str | None:
    """The first non-empty line of a resume/SOP is almost always the name --
    UNLESS it's a certificate/transcript title line ("CERTIFICATE OF
    ACHIEVEMENT"), which is shaped exactly like a name (short, capitalized)
    but isn't one."""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _DOCUMENT_TITLE_LINE.search(stripped):
            return None
        return stripped if _HEADER_NAME.match(stripped) else None
    return None


def _detect_relation_names(text: str) -> list[str]:
    """Every name flanking a D/O-style relationship indicator, both sides
    when a name precedes it on the same line, or just the one name that
    follows when the connector itself starts the line (a standalone
    "D/O Abdul Karim" line that doesn't repeat the applicant's own name)."""
    names: list[str] = []
    for match in _RELATION_NAME_PAIR.finditer(text):
        names.append(match.group(1).strip())
        names.append(match.group(2).strip())
    for match in _RELATION_CONNECTOR_LINE_START.finditer(text):
        names.append(match.group(1).strip())
    return names


def _detect_certificate_names(text: str) -> list[str]:
    """A certificate/transcript recipient's name stated inline in a
    sentence ("certify that X", "awarded to X") rather than as a header or
    signature line."""
    return [match.group(1).strip() for match in _CERTIFICATE_NAME_PHRASE.finditer(text)]


def _detect_signature_name(text: str) -> str | None:
    """A recommender/referee's own name, right after a closing salutation."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if _CLOSING_SALUTATION.match(line.strip()):
            for later in lines[i + 1 :]:
                stripped = later.strip()
                if not stripped:
                    continue
                match = _TITLED_NAME_LINE.match(stripped)
                return match.group(1) if match else None
    return None


def dedupe_names(names: list[str]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for name in names:
        key = name.lower()
        if key not in seen:
            seen.add(key)
            unique.append(name)
    return unique


def detect_names(text: str) -> list[str]:
    """Every name detectable in THIS ONE document via header/relation-pair/
    signature-block signals — no mutation, just detection.

    Used both by redact_pii() itself (to catch a document's OWN names) and
    by callers doing BATCH-WIDE name-sharing: collect this from every
    document in a batch BEFORE redacting any single one of them, so a name
    that's only anchored (header/signature/D-O pattern) in one document
    still gets redacted in a sibling document where it appears unanchored,
    mid-paragraph (e.g. a recommendation letter that never states the
    applicant's name as its own header, but the CV in the same batch does)."""
    names: list[str] = []
    header_name = _detect_header_name(text)
    if header_name:
        names.append(header_name)
    names.extend(_detect_relation_names(text))
    signature_name = _detect_signature_name(text)
    if signature_name:
        names.append(signature_name)
    names.extend(_detect_certificate_names(text))
    return names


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


def redact_pii(text: str, extra_names: list[str] | None = None) -> RedactionResult:
    """extra_names: names detected elsewhere (e.g. a batch-wide shared list
    built by calling detect_names() on every document in a batch before
    redacting any of them) — scrubbed here in addition to whatever this
    document's own signals detect locally."""
    count = 0

    def counted(pattern: re.Pattern[str], replacement: str, value: str) -> str:
        nonlocal count
        value, hits = pattern.subn(replacement, value)
        count += hits
        return value

    def scrub_name(name: str, value: str) -> str:
        """Exact phrase, each token, and no-space variants (adjacent-pair and
        full concatenation) — PDF text extraction sometimes drops the space
        between visually-separated words, so a header name detected with
        spaces must also be caught when it reappears concatenated."""
        value = counted(re.compile(re.escape(name), re.IGNORECASE), REDACTED_NAME, value)
        tokens = [t.strip(".'’-") for t in name.split()]
        long_tokens = [t for t in tokens if len(t) >= _NAME_TOKEN_MIN_CHARS]
        for token in long_tokens:
            value = counted(
                re.compile(rf"\b{re.escape(token)}\b", re.IGNORECASE), REDACTED_NAME, value
            )
        for i in range(len(long_tokens) - 1):
            pair = long_tokens[i] + long_tokens[i + 1]
            value = counted(
                re.compile(rf"\b{re.escape(pair)}\b", re.IGNORECASE), REDACTED_NAME, value
            )
        if len(long_tokens) > 2:
            full = "".join(long_tokens)
            value = counted(
                re.compile(rf"\b{re.escape(full)}\b", re.IGNORECASE), REDACTED_NAME, value
            )
        return value

    # ── detection phase: find every name BEFORE any pass mangles the text ──
    names_to_scrub = detect_names(text) + list(extra_names or [])

    # ── mutation phase: labeled lines first (their values may hold names/
    # addresses no generic pattern would catch), then the generic patterns,
    # then every detected name (local + batch-shared) ──
    def redact_label(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{match.group(1)}{REDACTED_VALUE}"

    text = _LABELED_LINE.sub(redact_label, text)
    text = _DOB_NO_SEP.sub(redact_label, text)
    text = counted(_EMAIL, REDACTED_EMAIL, text)
    text = counted(_PERSONAL_URL, REDACTED_URL, text)
    text = counted(_PHONE, REDACTED_PHONE, text)

    for name in dedupe_names(names_to_scrub):
        text = scrub_name(name, text)

    return RedactionResult(text=text, redactions=count)


def scan_pii(text: str) -> list[str]:
    """Exit guard: PII patterns found in text that is about to be stored."""
    findings: list[str] = []
    findings.extend(match.group(0) for match in _EMAIL.finditer(text))
    findings.extend(match.group(0) for match in _PERSONAL_URL.finditer(text))
    findings.extend(match.group(0) for match in _PHONE.finditer(text))
    return findings


def redact_filename(filename: str) -> str:
    """CRM exports sometimes embed the student's email in the filename itself
    (e.g. 'jane.doe@example.com_CV.docx') — original_filename is stored as-is
    otherwise, so it must go through the same email/phone patterns as document
    text before persisting."""
    return _PHONE.sub(REDACTED_PHONE, _EMAIL.sub(REDACTED_EMAIL, filename))


def extract_email_key(text: str) -> str | None:
    """The first email address found in text, lowercased — used in memory only,
    before redaction, as a batch-consistency fingerprint (never persisted raw)."""
    match = _EMAIL.search(text)
    return match.group(0).lower() if match else None
