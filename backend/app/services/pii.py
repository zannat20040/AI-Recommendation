"""Deterministic PII stripping — pass 1 of the alumni pipeline.

This runs BEFORE any LLM call, in memory, and only the redacted text is ever
persisted (roadmap Sprint 5: "deterministic (regex + NER), before any LLM
call, not instead of one"). The hard requirement: no name, email, or phone
number survives into anything stored.

What it catches, deterministically:
- emails, phone numbers, URLs with personal handles (linkedin/github/…)
- labeled identity lines ("Name: …", "Address: …", "Date of Birth: …",
  "Passport: …") — the value is redacted, the label kept
- the document's header name (a resume's first line is almost always the
  candidate's name) — and then EVERY later occurrence of that detected name,
  in any casing, including each name token on its own (the NER-lite step; a
  spaCy NER pass can be added behind the same function without changing
  callers)

scan_pii() is the exit guard: it re-checks any text that is about to be
stored (confirmed profile fields, the generated success story) and callers
must refuse to store on a hit.
"""

import re

from pydantic import BaseModel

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
# "Name: John Doe" / "Full Name - John Doe" / "Address: …" — label kept, value redacted
_LABELED_LINE = re.compile(
    r"^(\s*(?:full\s+)?(?:name|address|phone|mobile|email|e-mail|date\s+of\s+birth|dob|"
    r"passport(?:\s+(?:no|number))?|father'?s\s+name|mother'?s\s+name)\s*[:\-]\s*)(.+)$",
    re.IGNORECASE | re.MULTILINE,
)
# a resume header name: 2-4 capitalized alphabetic tokens, no digits/punctuation
_HEADER_NAME = re.compile(r"^[A-Z][a-zA-Z'’.-]+(?:\s+[A-Z][a-zA-Z'’.-]+){1,3}$")
_NAME_TOKEN_MIN_CHARS = 3  # skip initials like "M." when scrubbing name tokens


class RedactionResult(BaseModel):
    text: str
    redactions: int


def _detect_header_name(text: str) -> str | None:
    """The first non-empty line of a resume/SOP is almost always the name."""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        return stripped if _HEADER_NAME.match(stripped) else None
    return None


def redact_pii(text: str) -> RedactionResult:
    count = 0

    def counted(pattern: re.Pattern[str], replacement: str, value: str) -> str:
        nonlocal count
        value, hits = pattern.subn(replacement, value)
        count += hits
        return value

    # detect the name BEFORE other passes mangle the header line
    header_name = _detect_header_name(text)

    # labeled identity lines first: their values may hold names/addresses that
    # no generic pattern would catch
    def redact_label(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{match.group(1)}{REDACTED_VALUE}"

    text = _LABELED_LINE.sub(redact_label, text)
    text = counted(_EMAIL, REDACTED_EMAIL, text)
    text = counted(_PERSONAL_URL, REDACTED_URL, text)
    text = counted(_PHONE, REDACTED_PHONE, text)

    if header_name:
        # scrub the full name, then each individual name token, in any casing
        text = counted(re.compile(re.escape(header_name), re.IGNORECASE), REDACTED_NAME, text)
        for token in header_name.split():
            cleaned = token.strip(".'’-")
            if len(cleaned) >= _NAME_TOKEN_MIN_CHARS:
                text = counted(
                    re.compile(rf"\b{re.escape(cleaned)}\b", re.IGNORECASE),
                    REDACTED_NAME,
                    text,
                )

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
