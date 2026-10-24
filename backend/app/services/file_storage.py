"""FileStorage abstraction (2026-08-06) -- backs POST /files/upload and the
widget's student-document uploads.

Modeled on app.services.llm's StructuredLLM Protocol + get_structured_llm
factory (also used by app.services.ocr's PdfOcr), NOT app.services.email's
provider-precedence chain -- this is "one active backend, chosen by
config," not "try A, fall back to B."

The Protocol is deliberately minimal (upload only) -- read/delete would be
the natural next additions (matching pdf_sources.py's own read/write/delete
trio for local-disk PDFs) whenever something actually needs them, not
speculatively added now.

No local-disk fallback here, unlike email.py's log-the-code dev fallback:
an upload endpoint with nothing to actually store to should fail loudly
(503 via FileStorageNotConfiguredError), not silently pretend to succeed.

2026-10-01: CrmFileStorage is the real, sole upload backend -- the CRM's
own POST {crm_api_base_url}/upload (real contract confirmed live, see
crm_client.upload_file's own docstring), reusing the same Sanctum-login/
token-cache auth crm_client.py already has for the course-sync pipeline.
The CRM assigns its own final, unpredictable URL (its own timestamp-
prefixed filename, foreign domain) -- storage_path for a crm:// row stores
that FULL url, not a key, and resolving it back needs no settings at all
(resolve_crm_url is a pure strip-the-prefix). The CRM also gives us no
per-object Content-Disposition control, so the crm:// download path
proxies bytes through this backend (like the legacy local:// rows already
do) rather than redirecting, to keep "downloads as the original filename"
working.

2026-08-06 to 2026-10-01, the live backend was Cloudflare R2 (via minio,
S3-compatible). That upload path (R2FileStorage, the minio dependency, and
the r2_account_id/access_key/secret/bucket_name config it needed) was
removed 2026-10-24 -- CRM had already been the sole live upload path for
three weeks, R2 was only an unexercised "one-field revert" safety net, and
cutting it trims one more package out of an already slow/fragile backend
Docker build (see docs/roadmap.md 9.62/9.63). resolve_r2_url below is
DELIBERATELY KEPT, not removed: it's a pure string function (builds a URL
from settings.r2_public_base_url, no minio import, no network call) that
real files uploaded before the CRM switch still need -- a student_
submission_documents row with a pre-2026-10-01 `r2://<key>` storage_path
must stay downloadable, even though no new upload will ever produce one.
This is a read-only historical-data accommodation, not evidence R2 is
still a live upload backend.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol
from uuid import uuid4

import httpx
from redis.asyncio import Redis

from app.core.config import Settings
from app.services import crm_client

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # matches pdf_sources.MAX_PDF_BYTES


class FileStorageNotConfiguredError(Exception):
    def __init__(self, missing: str) -> None:
        super().__init__(f"{missing} is not configured")


class FileRejectedError(Exception):
    """A backend refused this specific file (e.g. the CRM's own file-type
    allow-list) -- distinct from FileStorageNotConfiguredError (a config
    problem) and FileTooLargeError (this codebase's own size policy), so a
    caller can surface the real, actionable reason instead of a generic
    storage failure."""


class FileTooLargeError(Exception):
    def __init__(self, size: int) -> None:
        super().__init__(f"file is {size} bytes; the limit is {MAX_UPLOAD_BYTES}")


class FileStorage(Protocol):
    async def upload(
        self, data: bytes, key: str, content_type: str, content_disposition: str | None = None
    ) -> str:
        """Stores `data` under `key` and returns a real, permanent, publicly
        reachable URL. Never raises for "already exists" -- overwrites, same
        as S3 PutObject semantics. content_disposition (e.g. 'attachment;
        filename="report.pdf"') is stored as real object metadata, returned
        on every future GET -- this is how a caller preserves "downloads as
        the original filename" once serving switches from proxying bytes
        through this backend to a direct redirect to the object's own URL."""
        ...


class CrmFileStorage:
    """The real CRM-backed implementation of FileStorage -- see this
    module's own docstring for the real, confirmed upload contract and why
    the returned "url" (not "key") is what storage_path ends up storing."""

    def __init__(self, settings: Settings, redis: Redis) -> None:
        self._settings = settings
        self._redis = redis

    async def upload(
        self, data: bytes, key: str, content_type: str, content_disposition: str | None = None
    ) -> str:
        # content_disposition is unused -- the CRM gives no per-object
        # metadata control (confirmed: its response has no such field, and
        # the uploaded object itself serves with no Content-Disposition
        # header at all). The crm:// download path in
        # student_submission_admin.py proxies bytes instead, to still
        # serve the original filename to the browser.
        filename = Path(key).name
        async with httpx.AsyncClient() as client:
            try:
                return await crm_client.upload_file(
                    client, self._redis, self._settings, filename, data, content_type
                )
            except crm_client.CrmUploadRejectedError as exc:
                raise FileRejectedError(str(exc)) from exc


def get_file_storage(settings: Settings, redis: Redis | None = None) -> FileStorage:
    """Raises FileStorageNotConfiguredError (never returns a fake/no-op
    storage) when the selected backend isn't fully configured -- an upload
    endpoint with nothing to store to must fail loudly, not silently
    pretend to work. "crm" is the only real upload provider (R2 upload was
    removed 2026-10-24, see this module's own docstring) -- redis is
    required for it (token caching, same as crm_client's course-sync
    usage). Any other settings.file_storage_provider value, including the
    historical "r2", raises here rather than returning something: reading
    an already-uploaded r2:// file still works via resolve_r2_url below,
    completely independent of this function, but nothing can upload a NEW
    file via R2 any more."""
    if settings.file_storage_provider != "crm":
        raise FileStorageNotConfiguredError(
            f"file_storage_provider={settings.file_storage_provider!r} "
            '(R2 upload was removed 2026-10-24; only "crm" is a valid upload provider now -- '
            "reading a pre-existing r2:// file still works via resolve_r2_url)"
        )
    if redis is None:
        raise FileStorageNotConfiguredError("redis (required for the crm file storage backend)")
    if not (settings.crm_api_email and settings.crm_api_password):
        raise FileStorageNotConfiguredError("CRM_API_EMAIL/CRM_API_PASSWORD")
    return CrmFileStorage(settings, redis)


async def upload_file(
    storage: FileStorage,
    data: bytes,
    original_filename: str,
    content_type: str,
    *,
    content_disposition: str | None = None,
) -> tuple[str, str, int]:
    """The policy layer on top of the raw FileStorage.upload -- size limit
    and key generation, so every FileStorage implementation only has to
    implement "store these bytes under this exact key," not decide keys or
    limits itself (matches pdf_sources.save_pdf being the policy layer over
    its own low-level _write_file). Returns (key, url, size_bytes).

    Key is a random id, not the original filename -- avoids collisions
    across concurrent uploads and avoids leaking a caller-controlled string
    directly into a storage path. The original extension is kept (not the
    rest of the filename) so the object still serves with a sensible
    filename-like URL and the correct browser behavior for that file type."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise FileTooLargeError(len(data))
    extension = Path(original_filename).suffix
    key = f"uploads/{uuid4().hex}{extension}"
    url = await storage.upload(data, key, content_type, content_disposition)
    return key, url, len(data)


_R2_SCHEME = "r2://"


def resolve_r2_url(settings: Settings, storage_path: str) -> str:
    """Turns an `r2://<key>` storage_path back into a real, fetchable URL --
    the read-side counterpart to upload_file's key generation. A pure
    string operation, no network call (unlike R2FileStorage.upload) --
    matches pdf_sources._local_path's own role as a resolve-only seam, not
    an I/O function. Kept as a plain function rather than a FileStorage
    method since resolving a key to a URL needs no live client/credentials,
    only the same public_base_url config already used at upload time."""
    if not storage_path.startswith(_R2_SCHEME):
        raise ValueError(f"not an r2:// storage_path: {storage_path!r}")
    key = storage_path.removeprefix(_R2_SCHEME)
    return f"{settings.r2_public_base_url.rstrip('/')}/{key}"


_CRM_SCHEME = "crm://"


def resolve_crm_url(storage_path: str) -> str:
    """Turns a `crm://<url>` storage_path back into the real url -- unlike
    resolve_r2_url, no settings needed at all, since the CRM's own
    assigned url was stored in full at upload time (see this module's own
    docstring for why, unlike R2's relative key)."""
    if not storage_path.startswith(_CRM_SCHEME):
        raise ValueError(f"not a crm:// storage_path: {storage_path!r}")
    return storage_path.removeprefix(_CRM_SCHEME)
