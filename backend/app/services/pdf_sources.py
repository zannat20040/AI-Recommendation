"""PDF sources uploaded as an alternative to scraping.

Deferred chunking (2026-08-15): upload only extracts text via
extract_pdf_text() and stores it as extracted_text -- the raw file is
never written to disk, and no chunking/AI call happens here. A PDF
mirrors a whitelist URL exactly: it is either active or removed, with no
intermediate "candidate"/"selected" phase. Chunking happens at scrape
time (app.services.scraping.get_pdf_sources_for_scrape ->
chunk_markdown()), reusing the exact same staging/tagging/delta/cutover
pipeline URL-scraped content already goes through. "Remove" flags
status='removed', never deletes — only the Purge action hard-deletes
(CLAUDE.md).

_local_path()/load_pdf_bytes()/_LOCAL_SCHEME/pdf_storage_dir are kept for a
DIFFERENT, still-real caller: student_submission_admin.get_submission_
document_location() reads legacy local://-stored student-submission
documents (pre-2026-08-06, before that pipeline switched to R2) through
these same functions. Nothing in this file's own upload path uses them
anymore, but they are not dead code.
"""

import asyncio
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import cutover, search_cache, universities
from app.services.pdf_section_splitting import extract_pdf_text
from app.services.whitelist import _FLAG_CHUNKS, RemoveCascadeError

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


class PdfContentRead(BaseModel):
    pdf_id: str
    original_filename: str
    status: str
    char_count: int
    extracted_text: str


class PdfRemovedEntry(BaseModel):
    pdf_id: str
    original_filename: str
    status: str
    chunks_superseded: int = 0  # still-staging chunks retired with the PDF
    chunks_flagged: int = 0  # live 'scraped' chunks flagged immediately (the flag cascade)


class PdfRestoredEntry(BaseModel):
    pdf_id: str
    original_filename: str
    status: str  # back to 'active'; content returns after the next scrape + cutover
    chunks_superseded: int = 0  # still-staging chunks retired with the PDF


_INSERT_PDF = text("""
    INSERT INTO university_pdf_sources
        (pdf_id, master_university_id, original_filename, extracted_text)
    VALUES (:pdf_id, :master_university_id, :original_filename, :extracted_text)
    RETURNING uploaded_at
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

# Only ever touches an ALREADY-ACTIVE row -- a removed one is left alone
# entirely (see replace_pdf_content's own docstring for why).
_REPLACE_ACTIVE_PDF_CONTENT = text("""
    UPDATE university_pdf_sources
    SET original_filename = :original_filename, extracted_text = :extracted_text,
        uploaded_at = CURRENT_TIMESTAMP
    WHERE pdf_id = :pdf_id AND master_university_id = :master_university_id AND status = 'active'
    RETURNING pdf_id, original_filename, status, uploaded_at
    """)

# removal retires the PDF's staged-but-not-live chunks in the SAME
# transaction — superseded chunks are excluded from cutover (no delete)
_SUPERSEDE_PDF_STAGING_CHUNKS = text("""
    UPDATE university_chunks SET superseded_at = CURRENT_TIMESTAMP
    WHERE pdf_id = :pdf_id AND status = 'staging' AND superseded_at IS NULL
    """)

# the flag cascade: a removed PDF's LIVE chunks stop serving immediately --
# flagged in Postgres and in the Pinecone vector metadata (confirmed) before
# the transaction commits, same safety order as the cutover flip and
# whitelist.py's own flag_url_removed (this mirrors it exactly)
_SELECT_LIVE_PDF_CHUNKS_FOR_UPDATE = text("""
    SELECT chunk_id FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND source_type = 'pdf' AND pdf_id = :pdf_id AND status = 'scraped'
    ORDER BY chunk_id
    FOR UPDATE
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
    # only the raw extracted text is persisted. Chunking is deferred to
    # scrape time (app.services.scraping.get_pdf_sources_for_scrape).
    extracted_text = await asyncio.to_thread(extract_pdf_text, data)

    pdf_id = f"pdf-{uuid4().hex[:12]}"
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _INSERT_PDF,
                {
                    "pdf_id": pdf_id,
                    "master_university_id": master_university_id,
                    "original_filename": original_filename,
                    "extracted_text": extracted_text,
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


async def flag_pdf_removed(
    engine: AsyncEngine, settings: Settings, redis: Redis, master_university_id: str, pdf_id: str
) -> PdfRemovedEntry:
    """Remove PDF — the flag cascade, all in one transaction, mirroring
    whitelist.py's flag_url_removed exactly:

    - the PDF source row is flagged 'removed' (never deleted)
    - its still-staging chunks are superseded (can never be promoted)
    - its LIVE chunks are flagged in Postgres AND in Pinecone (confirmed
      before commit) so the content stops serving immediately

    A Pinecone failure reverts the vector flip and rolls the whole removal
    back — the PDF stays active rather than half-removed.
    """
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
        live_ids = list(
            (
                await conn.execute(
                    _SELECT_LIVE_PDF_CHUNKS_FOR_UPDATE,
                    {"master_university_id": master_university_id, "pdf_id": pdf_id},
                )
            ).scalars()
        )
        if live_ids:
            await conn.execute(_FLAG_CHUNKS, {"chunk_ids": live_ids})
            statuses = {chunk_id: "flagged" for chunk_id in live_ids}
            try:
                await asyncio.to_thread(
                    cutover.apply_vector_statuses_sync, settings, statuses, True
                )
            except Exception as exc:
                # best-effort revert, then propagate: the transaction rolls
                # back so Postgres never disagrees with Pinecone
                revert = {chunk_id: "scraped" for chunk_id in live_ids}
                try:
                    await asyncio.to_thread(
                        cutover.apply_vector_statuses_sync, settings, revert, True
                    )
                    detail = "the Pinecone flip was reverted"
                except Exception as revert_exc:
                    detail = (
                        f"AND the Pinecone revert failed ({revert_exc}) — the next "
                        "cutover's consistency scan will heal the drift"
                    )
                raise RemoveCascadeError(
                    f"flagging live chunks in Pinecone failed ({exc}); the removal "
                    f"was rolled back and {detail} — retrying Remove is safe"
                ) from exc
        # commit here — Pinecone confirmed first
    if live_ids:
        # only when live content actually changed -- a PDF with no live
        # chunks yet (still staging-only) has nothing stale to invalidate
        await search_cache.invalidate_university(redis, master_university_id)
    return PdfRemovedEntry(
        pdf_id=row.pdf_id,
        original_filename=row.original_filename,
        status=row.status,
        chunks_superseded=superseded,
        chunks_flagged=len(live_ids),
    )


async def restore_pdf(
    engine: AsyncEngine, master_university_id: str, pdf_id: str
) -> PdfRestoredEntry:
    """Restore (un-flag) a removed PDF.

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


async def replace_pdf_content(
    engine: AsyncEngine,
    master_university_id: str,
    pdf_id: str,
    original_filename: str,
    data: bytes,
) -> PdfSourceRead | None:
    """Updates an ALREADY-ACTIVE PDF source's content IN PLACE (same
    pdf_id) instead of the flag-old-then-create-new pattern
    push_course_to_scrape uses for a manual (re-)push. Real motivation
    (2026-09-27): course_entries' edit-triggered auto-sync needs to
    refresh a course's pushed PDF and re-scrape it every time the course
    is edited, potentially often -- creating a fresh row (and a fresh
    'removed' row behind it) on every single edit would pile up
    dozens of retired rows per course over time for no benefit, where an
    in-place update leaves exactly one row throughout the course's life.

    This is safe against the rest of the pipeline (verified, 2026-09-27):
    scraping.py/cutover.py key everything off pdf_id + status='active',
    re-reading extracted_text fresh at scrape time -- never a cached
    snapshot elsewhere. Purge only ever deletes status='removed' rows, so
    it can never race with an update that only ever touches an active
    one. The only observable side effect is uploaded_at advancing (bumps
    this PDF to the top of the admin's "sort by upload date" PDF list) --
    intentional: it did just get fresh content.

    Returns None (a deliberate no-op, not an error) when the row isn't
    currently active -- i.e. it was manually removed by the data team.
    The caller (course_entries' auto-sync) treats that as "leave it
    alone": a manual removal must never be silently undone by an
    unrelated course edit, only a real, deliberate action (Restore, or
    the manual push-to-scrape action) brings it back.
    """
    if not data.startswith(_PDF_MAGIC):
        raise InvalidPdfError("file does not start with %PDF-")
    if len(data) > MAX_PDF_BYTES:
        raise PdfTooLargeError(len(data))
    extracted_text = await asyncio.to_thread(extract_pdf_text, data)
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _REPLACE_ACTIVE_PDF_CONTENT,
                {
                    "pdf_id": pdf_id,
                    "master_university_id": master_university_id,
                    "original_filename": original_filename,
                    "extracted_text": extracted_text,
                },
            )
        ).first()
    if row is None:
        return None
    return PdfSourceRead(
        pdf_id=row.pdf_id,
        master_university_id=master_university_id,
        original_filename=row.original_filename,
        status=row.status,
        uploaded_at=row.uploaded_at,
    )


async def read_pdf_content(
    engine: AsyncEngine, master_university_id: str, pdf_id: str
) -> PdfContentRead:
    """The raw extracted text of one PDF (what chunking/scraping actually
    reads). Removed PDFs stay readable -- an admin may want to see what was
    flagged -- so unlike scrape this does not filter on status."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT pdf_id, original_filename, status, extracted_text "
                    "FROM university_pdf_sources "
                    "WHERE pdf_id = :pdf_id AND master_university_id = :uid"
                ),
                {"pdf_id": pdf_id, "uid": master_university_id},
            )
        ).first()
    if row is None:
        raise PdfNotFoundError(pdf_id)
    body = row[3] or ""
    return PdfContentRead(
        pdf_id=row[0],
        original_filename=row[1],
        status=row[2],
        char_count=len(body),
        extracted_text=body,
    )
