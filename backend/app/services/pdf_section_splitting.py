"""Heading-based PDF section splitting: raw PDF bytes -> text -> a
deterministic list of (heading, content) sections.

Heading detection is a heuristic over extracted text lines: numbered
headings ("3.1 Entry Requirements"), ALL-CAPS lines, and short Title Case
lines count; anything ending in sentence punctuation does not. The split is
deterministic, so candidate section_index values listed in one request are
valid selectors in the next (see pdf_sections.py's selection/review flow,
which is the only real caller of split_sections()).
"""

import io
import re

from pydantic import BaseModel

MAX_HEADING_CHARS = 80
MAX_HEADING_WORDS = 10
# words allowed lowercase inside a Title Case heading
_TITLE_STOPWORDS = {
    "a",
    "an",
    "and",
    "at",
    "by",
    "for",
    "in",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
}
_NUMBERED_HEADING = re.compile(r"^\d+(\.\d+)*[.)]?\s+\S")
_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]*")


class PdfExtractionError(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(f"could not extract text from PDF: {detail}")


class SplitSection(BaseModel):
    section_index: int
    heading: str | None
    content: str


def extract_pdf_text(data: bytes) -> str:
    from pypdf import PdfReader  # deferred: pypdf import is measurably slow

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
    except Exception as exc:
        raise PdfExtractionError(str(exc)) from exc
    return "\n\n".join(page for page in pages if page.strip())


def _is_heading(line: str) -> bool:
    line = line.strip()
    if not line or len(line) > MAX_HEADING_CHARS:
        return False
    if line[-1] in ".,;!?":
        return False  # sentence-ish
    letters = [c for c in line if c.isalpha()]
    if not letters:
        return False
    if _NUMBERED_HEADING.match(line):
        return True
    if all(c.isupper() for c in letters):
        return True  # ALL CAPS
    words = _WORD.findall(line)
    if not words or len(words) > MAX_HEADING_WORDS:
        return False
    if not words[0][0].isupper():
        return False
    return all(w[0].isupper() or w.lower() in _TITLE_STOPWORDS for w in words)


def split_sections(text_content: str) -> list[SplitSection]:
    """Split extracted text into sections at detected headings.

    The text before the first heading becomes a heading-less preamble section.
    Sections with no body (e.g. two consecutive heading lines) are dropped —
    there is nothing in them worth selecting for embedding.
    """
    sections: list[SplitSection] = []
    heading: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        content = "\n".join(buffer).strip()
        if content:
            sections.append(
                SplitSection(section_index=len(sections), heading=heading, content=content)
            )

    for line in text_content.splitlines():
        if _is_heading(line):
            flush()
            heading = line.strip()
            buffer = []
        else:
            buffer.append(line)
    flush()
    return sections
