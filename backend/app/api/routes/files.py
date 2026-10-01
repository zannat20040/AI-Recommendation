"""Generic file storage (2026-08-06) -- POST /files/upload, backed by real
Cloudflare R2 today via app.services.file_storage. Real per-user RBAC
(app.core.admin_auth.require_permission), the same gate as the rest of the
admin panel -- this is admin-panel staff uploading their own files, not
CRM's own systems (crm_router stays on require_shared_secret exclusively;
see app.core.auth's own docstring on why that gate is CRM-only). The
"swappable storage backend" requirement (a future CRM file-storage API
replacing R2) is about who app.services.file_storage.get_file_storage
calls on the way OUT, never about who's allowed to call this route.

files:write (migration 54b86bdbec58) is a new permission key, not reused
from universities:write/alumni:write -- this endpoint isn't scoped to
either resource.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, status
from pydantic import BaseModel

from app.core.admin_auth import require_permission
from app.services.file_storage import (
    FileRejectedError,
    FileStorageNotConfiguredError,
    FileTooLargeError,
    get_file_storage,
    upload_file,
)

router = APIRouter(
    prefix="/files", tags=["files"], dependencies=[Depends(require_permission("files:write"))]
)


class UploadFileResponse(BaseModel):
    key: str
    url: str
    size_bytes: int


@router.post("/upload", response_model=UploadFileResponse, status_code=status.HTTP_201_CREATED)
async def upload(request: Request, file: UploadFile) -> UploadFileResponse:
    data = await file.read()
    try:
        storage = get_file_storage(request.app.state.settings, request.app.state.clients.redis)
        key, url, size_bytes = await upload_file(
            storage,
            data,
            file.filename or "upload",
            file.content_type or "application/octet-stream",
        )
    except FileStorageNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except FileTooLargeError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except FileRejectedError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return UploadFileResponse(key=key, url=url, size_bytes=size_bytes)
