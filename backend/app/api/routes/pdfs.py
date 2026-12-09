import logging

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, status
from sqlalchemy.exc import DBAPIError

from app.core.admin_auth import AdminUser, require_permission
from app.services import activity as activity_service
from app.services import pdf_sources as pdf_sources_service
from app.services.pdf_section_splitting import PdfExtractionError
from app.services.pdf_sources import (
    InvalidPdfError,
    PdfContentRead,
    PdfNotFoundError,
    PdfRemovedEntry,
    PdfRestoredEntry,
    PdfSourceRead,
    PdfTooLargeError,
)
from app.services.universities import UniversityNotFoundError
from app.services.whitelist import RemoveCascadeError

# PDFs are a sub-resource of universities (same admin page manages both) --
# folded into universities:read/write rather than a separate permission
# category, per-route not router-level for the same read/write-mixing
# reason as universities.py.
router = APIRouter(prefix="/universities/{university_id}/pdfs", tags=["pdfs"])
logger = logging.getLogger(__name__)

_write = Depends(require_permission("universities:write"))


@router.post("", response_model=PdfSourceRead, status_code=status.HTTP_201_CREATED)
async def upload_pdf(
    request: Request,
    university_id: str,
    file: UploadFile,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> PdfSourceRead:
    data = await file.read()
    filename = file.filename or "upload.pdf"
    try:
        result = await pdf_sources_service.save_pdf(
            request.app.state.clients.engine,
            request.app.state.settings,
            university_id,
            filename,
            data,
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except InvalidPdfError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except PdfTooLargeError as exc:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(exc)) from exc
    except PdfExtractionError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except DBAPIError as exc:
        # Safety net for any unexpected DB-layer failure (not just the NUL-byte
        # case this was written for) -- never surface raw DB internals to the
        # client, but keep the real traceback in the server log.
        logger.exception("unexpected database error during PDF upload")
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "upload failed, please try again or contact support",
        ) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "pdf_uploaded",
        entity_type="university",
        entity_id=university_id,
        detail=filename,
    )
    return result


@router.get(
    "/{pdf_id}/content",
    response_model=PdfContentRead,
    dependencies=[Depends(require_permission("universities:read"))],
)
async def pdf_content(request: Request, university_id: str, pdf_id: str) -> PdfContentRead:
    """What the system actually read from this PDF (its extracted text)."""
    try:
        return await pdf_sources_service.read_pdf_content(
            request.app.state.clients.engine, university_id, pdf_id
        )
    except PdfNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/{pdf_id}/remove", response_model=PdfRemovedEntry, dependencies=[_write])
async def remove_pdf(request: Request, university_id: str, pdf_id: str) -> PdfRemovedEntry:
    """Flag a PDF as removed — never a hard delete; only Purge hard-deletes.
    Its live chunks are flagged in Postgres + Pinecone in the same cascade,
    mirroring whitelist URL removal exactly."""
    try:
        clients = request.app.state.clients
        return await pdf_sources_service.flag_pdf_removed(
            clients.engine, request.app.state.settings, clients.redis, university_id, pdf_id
        )
    except PdfNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except RemoveCascadeError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc


@router.post("/{pdf_id}/restore", response_model=PdfRestoredEntry, dependencies=[_write])
async def restore_pdf(request: Request, university_id: str, pdf_id: str) -> PdfRestoredEntry:
    """Restore (un-flag) a removed PDF; it re-enters the next scrape run."""
    try:
        return await pdf_sources_service.restore_pdf(
            request.app.state.clients.engine, university_id, pdf_id
        )
    except PdfNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
