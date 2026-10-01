"""FileStorage abstraction (2026-08-06) -- backs POST /files/upload with a
real Cloudflare R2 bucket today, designed to be swapped for a different real
backend (e.g. the CRM team's own file-storage API, once one exists) without
touching the endpoint contract.

Modeled on app.services.llm's StructuredLLM Protocol + get_structured_llm
factory (also used by app.services.ocr's PdfOcr), NOT app.services.email's
provider-precedence chain -- this is "one active backend, chosen by
config," not "try A, fall back to B." A future CrmFileStorage implementing
the same FileStorage Protocol would only need a new branch in
get_file_storage below; nothing else in this codebase would change.

The Protocol is deliberately minimal (upload only) -- read/delete would be
the natural next additions (matching pdf_sources.py's own read/write/delete
trio for local-disk PDFs) whenever something actually needs them, not
speculatively added now.

R2 via minio (real S3-compatible endpoint, confirmed via Cloudflare's own
docs, not assumed): endpoint=f"{account_id}.r2.cloudflarestorage.com",
region="auto". Switched from boto3 2026-08-09 (real weight audit): boto3's
real installed size (boto3+botocore+s3transfer+jmespath) was 22.62MB, 76%
of which was botocore/data/'s JSON service definitions for 431 AWS services
this project never calls -- real usage was always exactly one client + one
put_object call. minio is a real, vetted S3-compatible-only SDK with its
own complete AWS SigV4 signer (minio/signer.py, confirmed by reading it) --
same class of real signing library boto3 was, just scoped to S3, not a
hand-rolled implementation. minio is sync-only, same as boto3 was; wrapped
in asyncio.to_thread rather than switching to httpx (this project's usual
"no SDK needed for one POST" convention -- see email.py's own docstring)
because AWS SigV4 request signing by hand is a real correctness/security
risk to get subtly wrong, unlike Resend/EmailJS's plain bearer-token JSON
POSTs. Same asyncio.to_thread escape hatch pdf_sources.py already uses for
its own sync (pathlib) I/O.

Objects are served via the bucket's "Public Development URL"
(pub-<hex>.r2.dev, config.py's r2_public_base_url) -- Cloudflare's own docs
call this a rate-limited debug hostname, not a production CDN. A custom
domain needs shabujglobal.com added to Cloudflare, blocked on the same
DNS-access gap as Resend's domain verification (email.py); switching later
is a config-only change to that one field.

No local-disk fallback here, unlike email.py's log-the-code dev fallback:
an upload endpoint with nothing to actually store to should fail loudly
(503 via FileStorageNotConfiguredError), not silently pretend to succeed.

2026-08-06, second real caller: student_submissions.py's widget document
uploads switched from local disk to this same abstraction, storing
`r2://<key>` in student_submission_documents.storage_path -- the exact
same scheme-prefixed-string-in-one-TEXT-column convention
university_pdf_sources.storage_path already documents (`local://` dev,
never-built `spaces://` prod). resolve_r2_url below is the read-side
counterpart, resolving that prefix back to a real URL without needing a
live client. The two download routes now issue a real redirect to that
URL for r2:// rows instead of proxying bytes through this backend --
content_disposition on upload is what keeps "downloads as the original
filename" working once the browser talks to R2 directly instead of this
backend's own Content-Disposition header.

2026-10-01: CrmFileStorage below is that predicted future second backend,
now real -- the CRM's own POST {crm_api_base_url}/upload (real contract
confirmed live, see crm_client.upload_file's own docstring), reusing the
same Sanctum-login/token-cache auth crm_client.py already has for the
course-sync pipeline. Selected via settings.file_storage_provider, now
the live default ("crm"); R2 stays fully implemented and selectable
("r2") as a one-field revert, not deleted. Unlike R2's relative `key`
(rebuildable from r2_public_base_url at read time, so a future base-URL
change needs no backfill), the CRM assigns its own final, unpredictable
URL (its own timestamp-prefixed filename, foreign domain) -- storage_path
for a crm:// row stores that FULL url, not a key, and resolving it back
needs no settings at all (resolve_crm_url is a pure strip-the-prefix).
The CRM also gives us no per-object Content-Disposition control the way
R2's metadata does, so the crm:// download path proxies bytes through
this backend (like the legacy local:// rows already do) rather than
redirecting, to keep "downloads as the original filename" working.
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import httpx
from minio import Minio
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


class R2FileStorage:
    """The real Cloudflare R2 implementation of FileStorage -- see this
    module's own docstring for why minio (not raw httpx) and why the
    r2.dev public URL rather than a signed/expiring one."""

    def __init__(
        self,
        account_id: str,
        access_key_id: str,
        secret_access_key: str,
        bucket_name: str,
        public_base_url: str,
    ) -> None:
        self._bucket_name = bucket_name
        self._public_base_url = public_base_url.rstrip("/")
        self._client = Minio(
            f"{account_id}.r2.cloudflarestorage.com",
            access_key=access_key_id,
            secret_key=secret_access_key,
            region="auto",
        )

    async def upload(
        self, data: bytes, key: str, content_type: str, content_disposition: str | None = None
    ) -> str:
        # minio's put_object takes a metadata dict, not per-header kwargs --
        # "content-disposition" (lowercase) is one of the real headers it
        # recognizes and sends as-is rather than prefixing with
        # X-Amz-Meta- (confirmed by reading minio/helpers.py's
        # normalize_headers/guess_user_metadata).
        metadata: dict[str, str] | None = None
        if content_disposition is not None:
            metadata = {"content-disposition": content_disposition}
        await asyncio.to_thread(
            self._client.put_object,
            self._bucket_name,
            key,
            io.BytesIO(data),
            length=len(data),
            content_type=content_type,
            metadata=metadata,
        )
        return f"{self._public_base_url}/{key}"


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
    pretend to work. Branches on settings.file_storage_provider the same
    way app.services.llm.get_structured_llm branches on settings.
    llm_provider -- not a change to this function's callers or to
    FileStorage itself. redis is only required for the "crm" branch
    (token caching, same as crm_client's course-sync usage); R2 callers
    can omit it."""
    if settings.file_storage_provider == "crm":
        if redis is None:
            raise FileStorageNotConfiguredError("redis (required for the crm file storage backend)")
        if not (settings.crm_api_email and settings.crm_api_password):
            raise FileStorageNotConfiguredError("CRM_API_EMAIL/CRM_API_PASSWORD")
        return CrmFileStorage(settings, redis)
    if not (
        settings.r2_account_id
        and settings.r2_access_key_id
        and settings.r2_secret_access_key
        and settings.r2_bucket_name
        and settings.r2_public_base_url
    ):
        raise FileStorageNotConfiguredError(
            "R2_ACCOUNT_ID/R2_ACCESS_KEY_ID/R2_SECRET_ACCESS_KEY/R2_BUCKET_NAME/R2_PUBLIC_BASE_URL"
        )
    return R2FileStorage(
        settings.r2_account_id,
        settings.r2_access_key_id,
        settings.r2_secret_access_key,
        settings.r2_bucket_name,
        settings.r2_public_base_url,
    )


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
