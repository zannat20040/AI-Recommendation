from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, status
from pydantic import BaseModel, Field

from app.core.admin_auth import require_permission
from app.services import pdf_sections as pdf_sections_service
from app.services import pdf_sources as pdf_sources_service
from app.services.pdf_section_splitting import PdfExtractionError
from app.services.pdf_sections import (
    InvalidSectionIndexError,
    SectionCandidate,
    SectionNotFoundError,
    SectionRemovedEntry,
    SectionRestoredEntry,
    SectionSelectionResult,
)
from app.services.pdf_sources import (
    InvalidPdfError,
    PdfNotFoundError,
    PdfRemovedEntry,
    PdfRestoredEntry,
    PdfSourceRead,
    PdfTooLargeError,
)
from app.services.universities import UniversityNotFoundError

# PDFs are a sub-resource of universities (same admin page manages both) --
# folded into universities:read/write rather than a separate permission
# category, per-route not router-level for the same read/write-mixing
# reason as universities.py.
router = APIRouter(prefix="/universities/{university_id}/pdfs", tags=["pdfs"])

_read = Depends(require_permission("universities:read"))
_write = Depends(require_permission("universities:write"))


class SectionCandidatesResponse(BaseModel):
    sections: list[SectionCandidate]


class SectionSelectRequest(BaseModel):
    section_indexes: list[int] = Field(min_length=1)


@router.post(
    "", response_model=PdfSourceRead, status_code=status.HTTP_201_CREATED, dependencies=[_write]
)
async def upload_pdf(request: Request, university_id: str, file: UploadFile) -> PdfSourceRead:
    data = await file.read()
    try:
        return await pdf_sources_service.save_pdf(
            request.app.state.clients.engine,
            request.app.state.settings,
            university_id,
            file.filename or "upload.pdf",
            data,
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except InvalidPdfError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except PdfTooLargeError as exc:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(exc)) from exc


@router.post("/{pdf_id}/remove", response_model=PdfRemovedEntry, dependencies=[_write])
async def remove_pdf(request: Request, university_id: str, pdf_id: str) -> PdfRemovedEntry:
    """Flag a PDF as removed — never a hard delete; only Purge hard-deletes."""
    try:
        return await pdf_sources_service.flag_pdf_removed(
            request.app.state.clients.engine, university_id, pdf_id
        )
    except PdfNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/{pdf_id}/restore", response_model=PdfRestoredEntry, dependencies=[_write])
async def restore_pdf(request: Request, university_id: str, pdf_id: str) -> PdfRestoredEntry:
    """Restore (un-flag) a removed PDF; its sections re-enter the next scrape run."""
    try:
        return await pdf_sources_service.restore_pdf(
            request.app.state.clients.engine, university_id, pdf_id
        )
    except PdfNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.get("/{pdf_id}/sections", response_model=SectionCandidatesResponse, dependencies=[_read])
async def list_sections(
    request: Request, university_id: str, pdf_id: str
) -> SectionCandidatesResponse:
    """Heading-split candidates for review — nothing is persisted here."""
    try:
        sections = await pdf_sections_service.list_section_candidates(
            request.app.state.clients.engine,
            request.app.state.settings,
            university_id,
            pdf_id,
        )
    except PdfNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except (PdfExtractionError, InvalidPdfError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return SectionCandidatesResponse(sections=sections)


@router.post(
    "/{pdf_id}/sections",
    response_model=SectionSelectionResult,
    status_code=status.HTTP_201_CREATED,
    dependencies=[_write],
)
async def select_sections(
    request: Request, university_id: str, pdf_id: str, payload: SectionSelectRequest
) -> SectionSelectionResult:
    """Persist the chosen sections (mirrors whitelist add: dedup, skip existing)."""
    try:
        return await pdf_sections_service.select_sections(
            request.app.state.clients.engine,
            request.app.state.settings,
            university_id,
            pdf_id,
            payload.section_indexes,
        )
    except PdfNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except (InvalidSectionIndexError, PdfExtractionError, InvalidPdfError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.post(
    "/{pdf_id}/sections/{section_id}/remove",
    response_model=SectionRemovedEntry,
    dependencies=[_write],
)
async def remove_section(
    request: Request, university_id: str, pdf_id: str, section_id: int
) -> SectionRemovedEntry:
    """Flag a selected section as removed — never a hard delete."""
    try:
        return await pdf_sections_service.flag_section_removed(
            request.app.state.clients.engine, university_id, pdf_id, section_id
        )
    except SectionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post(
    "/{pdf_id}/sections/{section_id}/restore",
    response_model=SectionRestoredEntry,
    dependencies=[_write],
)
async def restore_section(
    request: Request, university_id: str, pdf_id: str, section_id: int
) -> SectionRestoredEntry:
    """Restore (un-flag) a removed section; content returns after the next scrape + cutover."""
    try:
        return await pdf_sections_service.restore_section(
            request.app.state.clients.engine, university_id, pdf_id, section_id
        )
    except SectionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
