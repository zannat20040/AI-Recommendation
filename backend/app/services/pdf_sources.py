"""PDF sources uploaded as an alternative to scraping.

Extract-then-discard (2026-08-14): the raw file is never written to disk.
save_pdf() extracts text and heading-splits it into candidate sections
in-memory, right at upload, persisting only candidate_sections (JSONB) --
Review Sections (pdf_sections.py) reads that back instead of re-deriving it
live from a stored file every request. "Remove" flags status='removed',
never deletes — only the Purge action hard-deletes (CLAUDE.md).

_local_path()/load_pdf_bytes()/_LOCAL_SCHEME/pdf_storage_dir are kept for a
DIFFERENT, still-real caller: student_submission_admin.get_submission_
document_location() reads legacy local://-stored student-submission
documents (pre-2026-08-06, before that pipeline switched to R2) through
these same functions. Nothing in this file's own upload path uses them
anymore, but they are not dead code.
"""

import asyncio
import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import universities
from app.services.pdf_section_splitting import SplitSection, extract_pdf_text, split_sections

MAX_PDF_BYTES = 25 * 1024 * 1024
_PDF_MAGIC = b"%PDF-"
_LOCAL_SCHEME = "local://"


class InvalidPdfError(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(f"not a valid PDF: {detail}")


class PdfTooLargeError(Exception):
    def __init__(self, size: int) -> None:
        super().__init__(f"PDF is {size} bytes; the limit is {MAX_PDF_BYTES}")


class PdfNotFoundError(Exception):
    def __init__(self, pdf_id: str) -> None:
        super().__init__(f"pdf {pdf_id!r} does not exist for this university (or was removed)")
        self.pdf_id = pdf_id


class PdfSourceRead(BaseModel):
    pdf_id: str
    master_university_id: str
    original_filename: str
    status: str
    uploaded_at: datetime


class PdfRemovedEntry(BaseModel):
    pdf_id: str
    original_filename: str
    status: str
    chunks_superseded: int = 0  # still-staging chunks retired with the PDF


class PdfRestoredEntry(BaseModel):
    pdf_id: str
    original_filename: str
    status: str  # back to 'active'; sections re-chunk on the next scrape
    chunks_superseded: int = 0  # still-staging chunks retired with the PDF


_INSERT_PDF = text("""
    INSERT INTO university_pdf_sources
        (pdf_id, master_university_id, original_filename, candidate_sections)
    VALUES (:pdf_id, :master_university_id, :original_filename, CAST(:candidate_sections AS JSONB))
    RETURNING uploaded_at
    """)

_SELECT_ACTIVE_PDF = text("""
    SELECT pdf_id, master_university_id, original_filename, status, uploaded_at
    FROM university_pdf_sources
    WHERE pdf_id = :pdf_id AND master_university_id = :master_university_id AND status = 'active'
    """)

_SELECT_CANDIDATE_SECTIONS = text("""
    SELECT candidate_sections FROM university_pdf_sources
    WHERE pdf_id = :pdf_id AND master_university_id = :master_university_id AND status = 'active'
    """)

# flag, never delete: removed rows stay for audit; only Purge hard-deletes (CLAUDE.md)
_FLAG_PDF_REMOVED = text("""
    UPDATE university_pdf_sources SET status = 'removed'
    WHERE pdf_id = :pdf_id AND master_university_id = :master_university_id AND status = 'active'
    RETURNING pdf_id, original_filename, status
    """)

_RESTORE_PDF = text("""
    UPDATE university_pdf_sources SET status = 'active'
    WHERE pdf_id = :pdf_id AND master_university_id = :master_university_id AND status = 'removed'
    RETURNING pdf_id, original_filename, status
    """)

# removal retires the PDF's staged-but-not-live chunks (all sections) in the
# SAME transaction — superseded chunks are excluded from cutover (no delete)
_SUPERSEDE_PDF_STAGING_CHUNKS = text("""
    UPDATE university_chunks SET superseded_at = CURRENT_TIMESTAMP
    WHERE pdf_id = :pdf_id AND status = 'staging' AND superseded_at IS NULL
    """)


def _local_path(settings: Settings, storage_path: str) -> Path:
    """Still real: resolves legacy local://-stored STUDENT SUBMISSION
    documents (student_submission_admin.get_submission_document_location),
    not anything in this file's own upload path anymore."""
    if not storage_path.startswith(_LOCAL_SCHEME):
        raise InvalidPdfError(f"unsupported storage scheme in {storage_path!r}")
    return Path(settings.pdf_storage_dir) / storage_path.removeprefix(_LOCAL_SCHEME)


async def load_pdf_bytes(settings: Settings, storage_path: str) -> bytes:
    return await asyncio.to_thread(_local_path(settings, storage_path).read_bytes)


async def save_pdf(
    engine: AsyncEngine,
    settings: Settings,
    master_university_id: str,
    original_filename: str,
    data: bytes,
) -> PdfSourceRead:
    if not data.startswith(_PDF_MAGIC):
        raise InvalidPdfError("file does not start with %PDF-")
    if len(data) > MAX_PDF_BYTES:
        raise PdfTooLargeError(len(data))
    if not await universities.university_exists(engine, master_university_id):
        raise universities.UniversityNotFoundError(master_university_id)

    # Extract-then-discard: the file itself is never written anywhere --
    # only the heading-split candidates derived from it are persisted.
    text_content = await asyncio.to_thread(extract_pdf_text, data)
    sections = split_sections(text_content)
    candidate_sections = json.dumps([s.model_dump() for s in sections])

    pdf_id = f"pdf-{uuid4().hex[:12]}"
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _INSERT_PDF,
                {
                    "pdf_id": pdf_id,
                    "master_university_id": master_university_id,
                    "original_filename": original_filename,
                    "candidate_sections": candidate_sections,
                },
            )
        ).one()
    return PdfSourceRead(
        pdf_id=pdf_id,
        master_university_id=master_university_id,
        original_filename=original_filename,
        status="active",
        uploaded_at=row.uploaded_at,
    )


async def get_pdf_candidate_sections(
    engine: AsyncEngine, master_university_id: str, pdf_id: str
) -> list[SplitSection]:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                _SELECT_CANDIDATE_SECTIONS,
                {"pdf_id": pdf_id, "master_university_id": master_university_id},
            )
        ).first()
    if row is None:
        raise PdfNotFoundError(pdf_id)
    return [SplitSection(**section) for section in row.candidate_sections]


async def get_active_pdf(
    engine: AsyncEngine, master_university_id: str, pdf_id: str
) -> PdfSourceRead:
    async with engine.connect() as conn:
        row = (
            (
                await conn.execute(
                    _SELECT_ACTIVE_PDF,
                    {"pdf_id": pdf_id, "master_university_id": master_university_id},
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise PdfNotFoundError(pdf_id)
    return PdfSourceRead(**dict(row))


async def flag_pdf_removed(
    engine: AsyncEngine, master_university_id: str, pdf_id: str
) -> PdfRemovedEntry:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _FLAG_PDF_REMOVED,
                {"pdf_id": pdf_id, "master_university_id": master_university_id},
            )
        ).first()
        if row is None:
            raise PdfNotFoundError(pdf_id)
        superseded = (
            await conn.execute(_SUPERSEDE_PDF_STAGING_CHUNKS, {"pdf_id": pdf_id})
        ).rowcount
    return PdfRemovedEntry(
        pdf_id=row.pdf_id,
        original_filename=row.original_filename,
        status=row.status,
        chunks_superseded=superseded,
    )


async def restore_pdf(
    engine: AsyncEngine, master_university_id: str, pdf_id: str
) -> PdfRestoredEntry:
    """Restore (un-flag) a removed PDF; its selected sections re-enter the pipeline.

    Superseded chunks stay superseded — content returns with the next
    scrape + cutover, never by resurrecting possibly-stale chunks.
    """
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _RESTORE_PDF,
                {"pdf_id": pdf_id, "master_university_id": master_university_id},
            )
        ).first()
    if row is None:
        raise PdfNotFoundError(pdf_id)
    return PdfRestoredEntry(
        pdf_id=row.pdf_id, original_filename=row.original_filename, status=row.status
    )
