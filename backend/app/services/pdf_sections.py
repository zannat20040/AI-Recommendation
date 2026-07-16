"""Heading-based PDF section splitting and the section-selection review flow.

Mirrors the whitelist UX for links (CLAUDE.md): GET sections returns
*candidates* from a deterministic heading split of the stored file — nothing
is persisted; POST sections persists only the ones the admin selected (dedup
by section_index, like the whitelist dedups by normalized_url); "remove"
flags status='removed', never deletes.

Heading detection is a heuristic over extracted text lines: numbered headings
("3.1 Entry Requirements"), ALL-CAPS lines, and short Title Case lines count;
anything ending in sentence punctuation does not. The split is deterministic,
so candidate section_index values listed in one request are valid selectors
in the next.
"""

import asyncio
import io
import re

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import pdf_sources
from app.services.data_tagging import suggest_data_type_for_text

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


class SectionNotFoundError(Exception):
    def __init__(self, section_id: int) -> None:
        super().__init__(f"section {section_id} does not exist for this PDF (or was removed)")
        self.section_id = section_id


class InvalidSectionIndexError(Exception):
    def __init__(self, bad_indexes: list[int], section_count: int) -> None:
        super().__init__(
            f"section indexes {sorted(bad_indexes)} are out of range — "
            f"this PDF splits into {section_count} sections (0..{section_count - 1})"
        )


class SplitSection(BaseModel):
    section_index: int
    heading: str | None
    content: str


class SectionCandidate(SplitSection):
    char_count: int
    suggested_data_type: str | None
    already_selected: bool


class SelectedSection(BaseModel):
    id: int
    section_index: int
    heading: str | None
    data_type: str | None


class SectionSelectionResult(BaseModel):
    added: list[SelectedSection]
    skipped_existing: list[int]


class SectionRemovedEntry(BaseModel):
    id: int
    section_index: int
    heading: str | None
    status: str
    chunks_superseded: int = 0  # still-staging chunks retired with the section


class SectionRestoredEntry(BaseModel):
    id: int
    section_index: int
    heading: str | None
    status: str  # back to 'active'; content returns after the next scrape + cutover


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


def _suggest_section_data_type(section: SplitSection) -> str | None:
    # tag by heading when there is one; the preamble falls back to its opening text
    return suggest_data_type_for_text(
        section.heading if section.heading is not None else section.content[:300]
    )


_SELECT_SECTION_INDEXES = text("""
    SELECT section_index FROM university_pdf_sections
    WHERE pdf_id = :pdf_id AND master_university_id = :master_university_id
    """)

_INSERT_SECTION = text("""
    INSERT INTO university_pdf_sections
        (pdf_id, master_university_id, section_index, heading, content, data_type)
    VALUES
        (:pdf_id, :master_university_id, :section_index, :heading, :content, :data_type)
    RETURNING id
    """)

# flag, never delete (CLAUDE.md)
_FLAG_SECTION_REMOVED = text("""
    UPDATE university_pdf_sections SET status = 'removed'
    WHERE id = :section_id AND pdf_id = :pdf_id
      AND master_university_id = :master_university_id AND status = 'active'
    RETURNING id, section_index, heading, status
    """)

# removal retires the section's staged-but-not-live chunks in the SAME
# transaction — superseded chunks are excluded from cutover (no delete)
_SUPERSEDE_SECTION_STAGING_CHUNKS = text("""
    UPDATE university_chunks SET superseded_at = CURRENT_TIMESTAMP
    WHERE pdf_section_id = :section_id AND status = 'staging' AND superseded_at IS NULL
    """)

_RESTORE_SECTION = text("""
    UPDATE university_pdf_sections SET status = 'active'
    WHERE id = :section_id AND pdf_id = :pdf_id
      AND master_university_id = :master_university_id AND status = 'removed'
    RETURNING id, section_index, heading, status
    """)


async def _split_stored_pdf(
    engine: AsyncEngine, settings: Settings, master_university_id: str, pdf_id: str
) -> list[SplitSection]:
    pdf = await pdf_sources.get_active_pdf(engine, master_university_id, pdf_id)
    data = await pdf_sources.load_pdf_bytes(settings, pdf.storage_path)
    text_content = await asyncio.to_thread(extract_pdf_text, data)
    return split_sections(text_content)


async def list_section_candidates(
    engine: AsyncEngine, settings: Settings, master_university_id: str, pdf_id: str
) -> list[SectionCandidate]:
    sections = await _split_stored_pdf(engine, settings, master_university_id, pdf_id)
    async with engine.connect() as conn:
        result = await conn.execute(
            _SELECT_SECTION_INDEXES,
            {"pdf_id": pdf_id, "master_university_id": master_university_id},
        )
        # any-status, like the whitelist's normalized dedup: a removed section
        # is still "known" and can only be re-activated, not re-added
        persisted = set(result.scalars())
    return [
        SectionCandidate(
            **section.model_dump(),
            char_count=len(section.content),
            suggested_data_type=_suggest_section_data_type(section),
            already_selected=section.section_index in persisted,
        )
        for section in sections
    ]


async def select_sections(
    engine: AsyncEngine,
    settings: Settings,
    master_university_id: str,
    pdf_id: str,
    section_indexes: list[int],
) -> SectionSelectionResult:
    sections = await _split_stored_pdf(engine, settings, master_university_id, pdf_id)
    requested = sorted(set(section_indexes))
    bad = [i for i in requested if i < 0 or i >= len(sections)]
    if bad:
        raise InvalidSectionIndexError(bad, len(sections))

    async with engine.begin() as conn:
        result = await conn.execute(
            _SELECT_SECTION_INDEXES,
            {"pdf_id": pdf_id, "master_university_id": master_university_id},
        )
        persisted = set(result.scalars())

        added: list[SelectedSection] = []
        skipped: list[int] = []
        for index in requested:
            if index in persisted:
                skipped.append(index)
                continue
            section = sections[index]
            data_type = _suggest_section_data_type(section)
            row = (
                await conn.execute(
                    _INSERT_SECTION,
                    {
                        "pdf_id": pdf_id,
                        "master_university_id": master_university_id,
                        "section_index": section.section_index,
                        "heading": section.heading,
                        "content": section.content,
                        "data_type": data_type,
                    },
                )
            ).one()
            added.append(
                SelectedSection(
                    id=row.id,
                    section_index=section.section_index,
                    heading=section.heading,
                    data_type=data_type,
                )
            )
    return SectionSelectionResult(added=added, skipped_existing=skipped)


async def flag_section_removed(
    engine: AsyncEngine, master_university_id: str, pdf_id: str, section_id: int
) -> SectionRemovedEntry:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _FLAG_SECTION_REMOVED,
                {
                    "section_id": section_id,
                    "pdf_id": pdf_id,
                    "master_university_id": master_university_id,
                },
            )
        ).first()
        if row is None:
            raise SectionNotFoundError(section_id)
        superseded = (
            await conn.execute(_SUPERSEDE_SECTION_STAGING_CHUNKS, {"section_id": section_id})
        ).rowcount
    return SectionRemovedEntry(
        id=row.id,
        section_index=row.section_index,
        heading=row.heading,
        status=row.status,
        chunks_superseded=superseded,
    )


async def restore_section(
    engine: AsyncEngine, master_university_id: str, pdf_id: str, section_id: int
) -> SectionRestoredEntry:
    """Restore (un-flag) a removed section — it re-enters the next scrape run.

    Its superseded chunks stay superseded; cutover completeness will demand
    fresh staging chunks for the section, forcing the re-scrape.
    """
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _RESTORE_SECTION,
                {
                    "section_id": section_id,
                    "pdf_id": pdf_id,
                    "master_university_id": master_university_id,
                },
            )
        ).first()
    if row is None:
        raise SectionNotFoundError(section_id)
    return SectionRestoredEntry(
        id=row.id, section_index=row.section_index, heading=row.heading, status=row.status
    )
