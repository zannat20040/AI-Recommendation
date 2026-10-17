"""Alumni pipeline, steps 1-2: bulk upload / late-append intake and PASS 3's
automatic merge trigger. Split out of app/services/alumni.py, which still
owns the batch read-model (_batch_status_row/get_batch, called back into
here) and the review/outcome side of the pipeline.

1. bulk_upload: one call mints ONE batch_id; per file — extract text, PASS 1
   deterministic PII strip (in memory; the raw file/text is never
   persisted), PASS 2 LLM structured extraction over the REDACTED text.
   EVERY file gets a staging row, success or failure — nothing silently
   disappears.
2. PASS 3 (app/services/alumni_merge.py) runs ONCE, right after every
   document in this call finishes Pass 2 — an AI call that merges every
   successfully-extracted document's profile into ONE profile, weighing
   certificates/transcripts as authoritative for the degree-fact bundle and
   SOPs/CVs/recommendation letters as supplementary. The result (chosen
   values + per-field source document(s) + a conflicting flag) is PERSISTED
   (alumni_batches.ai_merged_profile) — reading a batch (list_pending/
   list_stored/get_batch, app/services/alumni.py) reads that persisted
   result, it does NOT re-run the merge. A merge failure (rate limit,
   provider error) is persisted as ai_merge_error instead of losing the
   whole bulk_upload/add_documents call; the batch still appears in review
   with a visible error and can be retried via remerge_batch().
3. add_documents: a batch accepts more files at ANY review_status, including
   'stored' — appending to an already-reviewed/stored batch reopens it to
   'pending_review' WITHOUT clearing confirmed_profile/alumni_id, so a
   document discovered late amends the existing record instead of
   duplicating it. The merge (step 2) reruns and re-persists over the FULL
   document set, not just the newly added files.
"""

import asyncio
import hashlib
import io
import logging
import posixpath
from pathlib import Path
from uuid import uuid4

import pyzipper
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.alumni import (
    _SELECT_DOCS_FOR_BATCH,
    BatchDocumentStatus,
    StagedBatch,
    _batch_status_row,
    _parse_json,
    get_batch,
)
from app.services.alumni_extraction import DocumentExtraction, extract_profile
from app.services.alumni_merge import DocumentProfile, merge_documents
from app.services.document_text import extract_document_text
from app.services.llm import StructuredLLM, get_structured_llm
from app.services.ocr import get_pdf_ocr
from app.services.pii import (
    dedupe_names,
    detect_names,
    extract_email_key,
    redact_filename,
    redact_pii,
)
from app.services.pii_llm import detect_names_llm

logger = logging.getLogger(__name__)

MAX_DOCUMENT_BYTES = 15 * 1024 * 1024

# ZIP-based bulk upload (2026-08-16): one ZIP = one student's full document
# folder = one new batch, unzipped server-side into the exact same
# (filename, bytes) list bulk_upload() already takes -- zero new logic
# downstream of extraction.
#  real uploads in production were genuinely bigger than 40MB (a student's
# full document folder -- CAS, passport, several transcripts/certificates,
# scanned financial/sponsor docs -- easily runs past it) and were being
# rejected with no path forward except splitting the zip by hand. Raised to
# match nginx.conf's own client_max_body_size (50M, set in the §9.39
# incident) exactly -- going any higher would just move the rejection to a
# silent nginx 413 instead of this backend's own clear error message, the
# same two-tier mismatch that incident already root-caused once.
MAX_ZIP_BYTES = 50 * 1024 * 1024  # the uploaded zip file's own (compressed) size
# The real zip-bomb guard: summed from each entry's own file_size in the
# zip's central directory metadata, readable via .infolist() WITHOUT
# decompressing a single byte -- checked before any .read() call, so a
# declared bomb is rejected before any decompression happens.
MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
# Same reasoning as MAX_ZIP_BYTES above: a real student document folder
# (CAS + passport + transcripts + certificates + financial/sponsor docs +
# photos of each, sometimes multiple scans per document) regularly runs
# past 35 -- raised again (30 -> 35 -> 50) after a second real rejection in
# the same week, this time with real headroom instead of another one-off bump.
MAX_FILES_PER_ZIP = 50

# Background-processing handoff (2026-10, real incident: bulk_upload_zip's
# synchronous OCR+redaction+LLM pipeline for a many-document zip could
# easily exceed any reverse proxy's own timeout -- the request got cut off
# with a client-visible error even though the backend kept working and the
# batch was created successfully regardless). Moved off the request/response
# cycle the same way Purge was (see cutover.py/admin_actions.py): the route
# writes the upload to this shared directory (same volume backend and
# celery-worker both mount, settings.pdf_storage_dir -- see
# docker-compose.prod.yml) and enqueues process_alumni_zip_upload
# (app/worker.py), which reads it back, deletes it immediately, then calls
# bulk_upload_zip below completely unchanged. A temp zip never outlives one
# task run; nothing here is a permanent store the way R2/the CRM are.
_TEMP_ZIP_UPLOAD_SUBDIR = "tmp-alumni-zip-uploads"


async def stage_temp_zip(settings: Settings, zip_bytes: bytes) -> str:
    directory = Path(settings.pdf_storage_dir) / _TEMP_ZIP_UPLOAD_SUBDIR
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
    path = directory / f"{uuid4().hex}.zip"
    await asyncio.to_thread(path.write_bytes, zip_bytes)
    return str(path)


class ZipValidationError(Exception):
    """Base for every zip-rejection reason below -- lets the route map all
    of them to one clean validation error without five separate except
    clauses."""


class ZipTooLargeError(ZipValidationError):
    def __init__(self, size: int) -> None:
        super().__init__(f"zip file is {size} bytes; the limit is {MAX_ZIP_BYTES}")


class InvalidZipError(ZipValidationError):
    def __init__(self, detail: str) -> None:
        super().__init__(f"could not open zip file: {detail}")


class UnsafeZipEntryError(ZipValidationError):
    def __init__(self, entry_name: str) -> None:
        super().__init__(f"zip entry {entry_name!r} has an unsafe path and was rejected")


class TooManyZipEntriesError(ZipValidationError):
    def __init__(self, count: int) -> None:
        super().__init__(f"zip contains {count} files; the limit is {MAX_FILES_PER_ZIP}")


class ZipContentTooLargeError(ZipValidationError):
    def __init__(self, total_size: int) -> None:
        super().__init__(
            f"zip's uncompressed content is {total_size} bytes; the limit is "
            f"{MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES}"
        )


class NoReadableZipEntriesError(ZipValidationError):
    def __init__(self, skipped: list[tuple[str, str]]) -> None:
        reasons = "; ".join(f"{name}: {reason}" for name, reason in skipped)
        super().__init__(f"every file in this zip failed to read -- {reasons}")


def _is_safe_zip_entry_name(name: str) -> bool:
    """Zip entry names use forward slashes per spec -- a name containing a
    backslash, an absolute path, or any path-traversal segment is rejected
    outright. The entry name becomes original_filename (stored, displayed),
    so it's never trusted as-is, even though the classic zip-slip exploit
    (extractall() writing outside the target directory) doesn't literally
    apply here: entries are only ever read into memory via ZipFile.read(),
    never extracted to a real filesystem path."""
    if not name or "\\" in name or name.startswith("/"):
        return False
    normalized = posixpath.normpath(name)
    return (
        normalized != ".." and not normalized.startswith("../") and not posixpath.isabs(normalized)
    )


def _extract_zip_entries(
    zip_filename: str, zip_bytes: bytes, zip_password: str | None = None
) -> tuple[list[tuple[str, bytes]], list[tuple[str, str]]]:
    """Validates BEFORE decompressing anything: entry names, total declared
    uncompressed size, and entry count are all checked from the zip's own
    central directory metadata first. Only once every check passes does
    this read a single entry's actual bytes.

    Returns (entries, skipped). skipped is (basename, reason) pairs for any
    entry that couldn't actually be READ at all -- encrypted (password
    missing/wrong, see zip_password below), a corrupted DEFLATE stream, an
    unsupported compression method (2026-08-16, real bug fix: archive.read()
    previously ran with no try/except here, so any one such entry crashed
    the WHOLE request with a raw, unhandled exception, even though every
    other entry -- and every entry the shared bulk_upload()/
    _stage_documents() pipeline itself ever sees -- is isolated per-item).
    This is a genuinely different category from an unsupported file TYPE
    (.jpg/.png/etc.): that case has real, readable bytes, just an extension
    extract_document_text() doesn't parse, and already becomes a normal
    per-document extraction_error row via _stage_documents()'s own existing
    handling -- unaffected by this fix. An entry that can't be read at all
    never has bytes to stage in the first place, so it's reported here
    instead, never reaching bulk_upload().

    zip_password (2026-10, real incident: an admin's zip tool AES-encrypts
    the WHOLE archive, not individual documents inside it -- ZipInfo shows
    compress_type=99, the WinZip AE-x marker, with the real method hidden
    in that extra field) uses pyzipper instead of the stdlib zipfile, since
    zipfile cannot decrypt AES zip entries at all (only legacy ZipCrypto),
    even given the right password -- it would raise NotImplementedError on
    every entry regardless of zip_password. pyzipper reads a normal,
    unencrypted zip exactly the same as zipfile (confirmed: same ZipInfo
    fields, same .read() behavior), so this applies unconditionally, not
    just when zip_password is given -- there is no unencrypted-only fast
    path to preserve here. This is a SEPARATE password from the one
    _stage_documents() below tries against an individual encrypted
    PDF/DOCX -- a zip can have either kind of protection, both, or
    neither, and this function only ever concerns itself with the archive
    layer."""
    if len(zip_bytes) > MAX_ZIP_BYTES:
        raise ZipTooLargeError(len(zip_bytes))
    try:
        archive = pyzipper.AESZipFile(io.BytesIO(zip_bytes))
        if zip_password is not None:
            archive.setpassword(zip_password.encode("utf-8"))
    except pyzipper.BadZipFile as exc:
        raise InvalidZipError(str(exc)) from exc

    file_infos = [info for info in archive.infolist() if not info.is_dir()]
    for info in file_infos:
        if not _is_safe_zip_entry_name(info.filename):
            raise UnsafeZipEntryError(info.filename)
    if len(file_infos) > MAX_FILES_PER_ZIP:
        raise TooManyZipEntriesError(len(file_infos))
    total_uncompressed = sum(info.file_size for info in file_infos)
    if total_uncompressed > MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES:
        raise ZipContentTooLargeError(total_uncompressed)

    # folds the zip's own (PII-redacted, same as any other filename) name
    # into each extracted document's filename -- lets staff tell which
    # batch came from which zip in the existing per-document list, with no
    # new schema/column needed.
    zip_label = redact_filename(zip_filename)
    entries: list[tuple[str, bytes]] = []
    skipped: list[tuple[str, str]] = []
    for info in file_infos:
        basename = posixpath.basename(info.filename)
        try:
            data = archive.read(info)
        except Exception as exc:
            skipped.append((basename, str(exc)))
            continue
        entries.append((f"[{zip_label}] {basename}", data))

    if not entries and skipped:
        raise NoReadableZipEntriesError(skipped)
    return entries, skipped


class BulkUploadResult(BaseModel):
    batch_id: str
    documents: list[BatchDocumentStatus]


class SkippedZipEntry(BaseModel):
    """One zip entry that couldn't be read at all -- never reached
    bulk_upload(), so it has no staging row of its own; see
    _extract_zip_entries()'s own docstring for why this is a distinct
    category from an unsupported file TYPE (which IS a real row, with a
    normal extraction_error)."""

    filename: str
    reason: str


class BulkUploadZipResult(BaseModel):
    batch_id: str
    documents: list[BatchDocumentStatus]
    skipped_entries: list[SkippedZipEntry]


_INSERT_BATCH = text(
    "INSERT INTO alumni_batches (batch_id, uploaded_by) VALUES (:batch_id, :uploaded_by)"
)

_SAVE_MERGE = text("""
    UPDATE alumni_batches
    SET ai_merged_profile = CAST(:ai_merged_profile AS JSONB), ai_merge_error = NULL
    WHERE batch_id = :batch_id
    """)

_SAVE_MERGE_ERROR = text("""
    UPDATE alumni_batches SET ai_merge_error = :ai_merge_error WHERE batch_id = :batch_id
    """)

_SET_BATCH_FILENAME_KEY_HASH = text("""
    UPDATE alumni_batches SET filename_key_hash = :filename_key_hash
    WHERE batch_id = :batch_id
    """)

_REOPEN_BATCH_FOR_REVIEW = text("""
    UPDATE alumni_batches SET review_status = 'pending_review'
    WHERE batch_id = :batch_id AND review_status <> 'pending_review'
    """)

_shared_llm: StructuredLLM | None = None


def _get_shared_llm(settings: Settings) -> StructuredLLM:
    """Reuses ONE StructuredLLM instance across every upload call in this
    process, instead of building a fresh one (get_structured_llm) per call.

    Real gap, 2026-10: get_structured_llm's multi-key RotatingStructuredLLM
    is deliberately designed so "which key is current" persists ACROSS
    calls (see its own docstring -- rotating off a just-rate-limited key
    is meant to stick, not get retried immediately). Calling
    get_structured_llm fresh on every single upload here silently defeated
    that: each call built a brand-new RotatingStructuredLLM starting back
    at key #1, so a key genuinely exhausted by one batch got hit again by
    the very next one instead of staying skipped -- with real production
    Gemini usage today, this showed up as "works for the first few
    uploads, then the same 429/503 errors every time after," even with 12
    keys configured. Module-level, not per-settings-value-keyed: get_settings()
    is itself @lru_cache'd (one Settings instance per process), so there is
    only ever one real settings object this could be built from in a given
    backend/celery-worker process anyway."""
    global _shared_llm
    if _shared_llm is None:
        _shared_llm = get_structured_llm(settings)
    return _shared_llm


_MARK_BATCH_HAS_LATE_APPEND = text("""
    UPDATE alumni_batches SET has_late_append = TRUE WHERE batch_id = :batch_id
    """)

_SELECT_NEXT_DOC_INDEX = text("""
    SELECT COALESCE(MAX(doc_index), -1) + 1 AS next_index
    FROM alumni_staging WHERE batch_id = :batch_id
    """)

_INSERT_STAGING = text("""
    INSERT INTO alumni_staging
        (upload_id, batch_id, doc_index, original_filename, filename_key_mismatch,
         redacted_text, pii_redactions, extracted_profile, extraction_error)
    VALUES
        (:upload_id, :batch_id, :doc_index, :original_filename, :filename_key_mismatch,
         :redacted_text, :pii_redactions, CAST(:extracted_profile AS JSONB), :extraction_error)
    RETURNING created_at
    """)


async def _run_and_persist_merge(engine: AsyncEngine, settings: Settings, batch_id: str) -> None:
    """Pass 3: run the AI merge over every successfully-extracted document in
    this batch (the full set, not just newly-added files) and persist the
    result. Never raises — a merge failure (rate limit, provider error, or a
    missing LLM key) is persisted as ai_merge_error so the batch still
    appears in review with a visible error and a retry action (see
    remerge_batch), instead of losing the whole bulk_upload/add_documents
    call over a transient LLM problem."""
    async with engine.connect() as conn:
        doc_rows = (await conn.execute(_SELECT_DOCS_FOR_BATCH, {"batch_id": batch_id})).all()
    succeeded = [
        DocumentProfile(
            upload_id=r.upload_id,
            original_filename=r.original_filename,
            profile=DocumentExtraction(**(_parse_json(r.extracted_profile) or {})),
        )
        for r in doc_rows
        if r.extraction_error is None and r.extracted_profile is not None
    ]
    try:
        llm = _get_shared_llm(settings)
        merged = await merge_documents(llm, succeeded)
    except Exception as exc:
        async with engine.begin() as conn:
            await conn.execute(
                _SAVE_MERGE_ERROR, {"batch_id": batch_id, "ai_merge_error": str(exc)}
            )
        return

    async with engine.begin() as conn:
        await conn.execute(
            _SAVE_MERGE, {"batch_id": batch_id, "ai_merged_profile": merged.model_dump_json()}
        )


async def _stage_documents(
    engine: AsyncEngine,
    settings: Settings,
    batch_id: str,
    files: list[tuple[str, bytes]],
    start_index: int,
    filename_key_hash: str | None,
    password: str | None = None,
) -> tuple[list[BatchDocumentStatus], str | None]:
    """Three stages for this call's files. EVERY outcome — oversized,
    unsupported type, text-extraction failure, LLM failure, or success —
    produces exactly one row; nothing is silently dropped. Returns the
    staged documents and the batch's filename_key_hash after this call
    (established by the first file with a detectable email in its
    filename, if any).

    Stage 1 extracts raw text for every file in this call (falling back to
    local Tesseract OCR — app/services/ocr.py — for a PDF that extracts
    to empty/near-empty text, the proven signature of a scanned image with
    no embedded text layer), without redacting any of them yet. Stage 2
    collects every name detect_names() (regex, free, instant) finds in each
    file, PLUS an LLM supplement (detect_names_llm(), pii.py) per file for
    phrasing regex's four anchored patterns don't cover — the confirmed
    real-world gap: a reference letter phrased "this letter refers to X
    employment..." states the name in a sentence shape none of
    header/relation-pair/signature/certificate anchors on. Both detectors'
    results go into one shared list across ALL files in this call — this is
    what catches a name that's anchored (or LLM-detected) in one document
    but only appears unanchored, mid-paragraph, in a sibling document (a
    recommendation letter that opens "To Whom It May Concern," and never
    states the applicant's name as its own header, while the CV in the same
    call does). An LLM detection failure for one file (rate limit, timeout,
    provider error) is logged and that file falls back to regex-only
    detection — it never aborts staging for the rest of the call. Stage 3 —
    PASS 1 of the pipeline proper — then redacts each document against its
    own signals PLUS that shared list, before PASS 2's LLM call sees
    anything. Raw text for every file is held in memory only until stage 3
    finishes; nothing raw is ever persisted.

    Scope note: sharing is limited to files processed together in this ONE
    call. A name first established by a document added in a LATER
    add_documents() call is not retroactively applied to documents already
    redacted and stored in an earlier call — their raw text no longer
    exists to re-redact, and persisting the shared name list itself across
    calls would mean storing raw PII in a new column, which defeats the
    point of this module.

    password (2026-10) is tried against every encrypted PDF/DOCX in this
    call's files -- one shared password for the whole call, matching the
    real admin workflow (documents protected before upload for transfer
    safety, all with the same password). Never persisted anywhere; used
    in-memory only, for the one extract_document_text() call per file."""
    # ── stage 1: extract raw text for every file; nothing redacted yet ──
    pdf_ocr = get_pdf_ocr(settings)  # None -> a scanned PDF fails loudly, not silently
    raw_texts: list[str | None] = []
    text_extraction_errors: list[str | None] = []
    for filename, data in files:
        if len(data) > MAX_DOCUMENT_BYTES:
            raw_texts.append(None)
            text_extraction_errors.append(
                f"file is {len(data)} bytes; the limit is {MAX_DOCUMENT_BYTES}"
            )
            continue
        try:
            raw_texts.append(
                await asyncio.to_thread(extract_document_text, filename, data, pdf_ocr, password)
            )
            text_extraction_errors.append(None)
        except Exception as exc:
            raw_texts.append(None)
            text_extraction_errors.append(str(exc))

    # ── stage 2: every name detectable ANYWHERE in this call's files,
    # collected BEFORE redacting any single one of them. Regex first (free,
    # instant), then an LLM supplement per file for phrasing regex's four
    # anchored patterns don't cover -- see detect_names_llm()'s docstring ──
    llm = _get_shared_llm(settings)
    detected_names: list[str] = []
    for (filename, _data), raw_text in zip(files, raw_texts, strict=True):
        if raw_text is None:
            continue
        detected_names.extend(detect_names(raw_text))
        try:
            detected_names.extend(await detect_names_llm(llm, raw_text))
        except Exception as exc:
            logger.warning(
                "LLM name detection failed for %r in batch %r; falling back to "
                "regex-only detection for this document: %s",
                filename,
                batch_id,
                exc,
            )
    shared_names = dedupe_names(detected_names)

    # ── stage 3: redact each document against its own signals + the shared
    # list, then PASS 2 structured extraction, then insert its row ──
    documents: list[BatchDocumentStatus] = []
    for offset, ((filename, _data), raw_text, text_error) in enumerate(
        zip(files, raw_texts, text_extraction_errors, strict=True)
    ):
        upload_id = f"upl-{uuid4().hex[:12]}"
        redacted_text: str | None = None
        pii_redactions = 0
        extracted: DocumentExtraction | None = None
        extraction_error = text_error

        if raw_text is not None:
            # PASS 1 — deterministic PII strip, before the LLM sees anything.
            # Only the redacted text survives past this line.
            redaction = redact_pii(raw_text, extra_names=shared_names)
            redacted_text, pii_redactions = redaction.text, redaction.redactions
            # PASS 2 — structured extraction over the redacted text. A
            # failure is recorded on the row; review can proceed from a
            # blank/partial merge. Broad except (2026-08-16, real bug fix):
            # this used to catch ONLY LLMRateLimitError, so any OTHER real
            # failure -- a non-rate-limit genai_errors.APIError (re-raised
            # as-is by llm.py), LLMOutputError (schema-conformance
            # failure), or anything else -- propagated straight out of
            # this loop and crashed the REST of the batch, even though
            # earlier documents in the same call had already committed
            # their own independent per-document transaction (each
            # iteration's `async with engine.begin()` below commits on
            # its own, it is not one all-or-nothing transaction for the
            # whole batch). Matches Stage 1/Stage 2's own existing broad
            # `except Exception` in this same function -- this module's
            # own docstring's invariant ("EVERY outcome... produces
            # exactly one row; nothing is silently dropped") must hold
            # for every real exception type, not just rate limits.
            try:
                extracted = await extract_profile(llm, redacted_text)
            except Exception as exc:
                extraction_error = str(exc)

        key = extract_email_key(filename)
        mismatch = False
        if key is not None:
            key_hash = hashlib.sha256(key.encode()).hexdigest()
            if filename_key_hash is None:
                filename_key_hash = key_hash
            elif key_hash != filename_key_hash:
                mismatch = True

        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    _INSERT_STAGING,
                    {
                        "upload_id": upload_id,
                        "batch_id": batch_id,
                        "doc_index": start_index + offset,
                        "original_filename": redact_filename(filename),
                        "filename_key_mismatch": mismatch,
                        "redacted_text": redacted_text,
                        "pii_redactions": pii_redactions,
                        "extracted_profile": extracted.model_dump_json() if extracted else None,
                        "extraction_error": extraction_error,
                    },
                )
            ).one()
        documents.append(
            BatchDocumentStatus(
                upload_id=upload_id,
                original_filename=redact_filename(filename),
                pii_redactions=pii_redactions,
                extraction_error=extraction_error,
                extracted_profile=extracted.model_dump() if extracted else None,
                filename_key_mismatch=mismatch,
                created_at=row.created_at,
            )
        )
    del raw_texts  # raw text is never persisted -- drop it once every document is redacted
    return documents, filename_key_hash


def _resolve_password(settings: Settings, password: str | None) -> str | None:
    """2026-10: CRM-exported documents are password-protected with one
    fixed, CRM-wide convention, never a per-upload secret an admin types in
    -- an explicitly given password still wins (e.g. a one-off manual
    upload that used a different password), but when none is given, the
    configured CRM convention is tried automatically. A blank setting
    resolves to None, same as no password at all."""
    return password or (settings.alumni_default_document_password or None)


async def bulk_upload(
    engine: AsyncEngine,
    settings: Settings,
    files: list[tuple[str, bytes]],
    password: str | None = None,
    uploaded_by: str | None = None,
) -> BulkUploadResult:
    """One call = one new batch (one review per real student).

    uploaded_by (2026-10) is the admin_users.user_id that STARTED this
    batch -- set once, here, never touched by a later add_documents() call
    on the same batch_id."""
    password = _resolve_password(settings, password)
    batch_id = f"bat-{uuid4().hex[:12]}"
    async with engine.begin() as conn:
        await conn.execute(_INSERT_BATCH, {"batch_id": batch_id, "uploaded_by": uploaded_by})
    documents, filename_key_hash = await _stage_documents(
        engine, settings, batch_id, files, start_index=0, filename_key_hash=None, password=password
    )
    if filename_key_hash is not None:
        async with engine.begin() as conn:
            await conn.execute(
                _SET_BATCH_FILENAME_KEY_HASH,
                {"batch_id": batch_id, "filename_key_hash": filename_key_hash},
            )
    await _run_and_persist_merge(engine, settings, batch_id)
    return BulkUploadResult(batch_id=batch_id, documents=documents)


async def bulk_upload_zip(
    engine: AsyncEngine,
    settings: Settings,
    zip_filename: str,
    zip_bytes: bytes,
    password: str | None = None,
    uploaded_by: str | None = None,
) -> BulkUploadZipResult:
    """One ZIP = one student's full document folder = one new batch.
    Unzips server-side (_extract_zip_entries, real safety checks before
    any decompression), then feeds the exact same (filename, bytes) list
    bulk_upload() already takes -- zero new logic downstream of
    extraction; review/merge/store are completely untouched.

    skipped_entries (2026-08-16) surfaces any zip entry _extract_zip_entries
    couldn't read at all (corrupted, unsupported compression, or still
    encrypted after the password attempt below) -- distinct from an
    unsupported file type, which already appears as a normal per-document
    extraction_error in `documents` via bulk_upload()'s own existing
    handling.

    password (2026-10, real incident: an admin's zip tool AES-encrypts the
    whole archive before upload, for transfer safety) is tried at BOTH
    layers this zip could be protected at -- the archive itself
    (_extract_zip_entries' zip_password) AND, for whichever entries that
    unlocks, any individual PDF/DOCX among them that's ALSO itself
    password-protected (bulk_upload -> _stage_documents ->
    extract_document_text). Resolved once here via _resolve_password (an
    explicit password wins; otherwise the configured CRM-wide convention,
    settings.alumni_default_document_password, is tried automatically --
    no admin typing needed for the normal CRM-export case) and the SAME
    resolved value is reused for both layers; a layer that isn't actually
    encrypted just ignores it."""
    password = _resolve_password(settings, password)
    entries, skipped = _extract_zip_entries(zip_filename, zip_bytes, zip_password=password)
    result = await bulk_upload(
        engine, settings, entries, password=password, uploaded_by=uploaded_by
    )
    return BulkUploadZipResult(
        batch_id=result.batch_id,
        documents=result.documents,
        skipped_entries=[SkippedZipEntry(filename=name, reason=reason) for name, reason in skipped],
    )


async def add_documents(
    engine: AsyncEngine,
    settings: Settings,
    batch_id: str,
    files: list[tuple[str, bytes]],
    password: str | None = None,
) -> StagedBatch:
    """Append late files to a batch at ANY review stage. Reopens a
    reviewed/stored batch to 'pending_review' without touching
    confirmed_profile/alumni_id, so a document discovered after storage
    amends the existing record on the next outcome call instead of
    duplicating it.

    If the batch already had documents before this call, the new files
    were NOT cross-checked against them for name redaction — detect_names()
    sharing only runs across files processed together in one call, and raw
    text from the earlier call no longer exists to re-scan. Flag this
    permanently on the batch (has_late_append) so the Review Modal can warn
    staff to double-check the newly added document(s) by hand."""
    password = _resolve_password(settings, password)
    status_row = await _batch_status_row(engine, batch_id)
    if status_row.review_status != "pending_review":
        async with engine.begin() as conn:
            await conn.execute(_REOPEN_BATCH_FOR_REVIEW, {"batch_id": batch_id})

    async with engine.connect() as conn:
        next_index = (
            (await conn.execute(_SELECT_NEXT_DOC_INDEX, {"batch_id": batch_id})).one().next_index
        )

    if next_index > 0:
        async with engine.begin() as conn:
            await conn.execute(_MARK_BATCH_HAS_LATE_APPEND, {"batch_id": batch_id})

    _, filename_key_hash = await _stage_documents(
        engine,
        settings,
        batch_id,
        files,
        start_index=next_index,
        filename_key_hash=status_row.filename_key_hash,
        password=password,
    )
    if filename_key_hash != status_row.filename_key_hash:
        async with engine.begin() as conn:
            await conn.execute(
                _SET_BATCH_FILENAME_KEY_HASH,
                {"batch_id": batch_id, "filename_key_hash": filename_key_hash},
            )
    await _run_and_persist_merge(engine, settings, batch_id)
    return await get_batch(engine, batch_id)


async def remerge_batch(engine: AsyncEngine, settings: Settings, batch_id: str) -> StagedBatch:
    """Explicit retry for a batch whose automatic merge (bulk_upload/
    add_documents) failed and left merge_error set — re-runs and re-persists
    pass 3 over the batch's current document set."""
    await _batch_status_row(engine, batch_id)  # raises BatchNotFoundError if missing
    await _run_and_persist_merge(engine, settings, batch_id)
    return await get_batch(engine, batch_id)
