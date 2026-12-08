"""Alumni pipeline: one batch = one review, merge, outcome, storage split."""

import asyncio
import io
import json
import logging
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
import pyzipper
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app
from app.services import alumni, alumni_intake, alumni_merge
from app.services.alumni import (
    AlreadyStoredError,
    BatchDocumentStatus,
    BatchNotFoundError,
    BatchStillLinkedError,
    ConfirmedProfile,
    MissingRequiredFieldsError,
    NotReviewedError,
    OutcomeRequest,
    PiiInInputError,
    StagedBatch,
    StoredAlumni,
    StoredBatchPage,
    StoredTabCounts,
    get_batch,
    list_pending,
    list_stored,
    map_outcome,
    save_review,
)
from app.services.alumni_extraction import DocumentExtraction
from app.services.alumni_intake import BulkUploadResult, add_documents, bulk_upload, remerge_batch
from app.services.alumni_merge import (
    _AiMergeResult,
    _BundleResult,
    _EnglishTestResult,
    _SourcedBool,
    _SourcedInt,
    _SourcedString,
)
from app.services.alumni_story import build_alumni_story_text
from app.services.llm import LLMOutputError, LLMRateLimitError
from app.services.pii_llm import CHUNK_SIZE, DetectedNames
from tests.conftest import ADMIN_AUTH_HEADERS

_SETTINGS = Settings(pinecone_api_key="pc-test", gemini_api_key="g-test")

RESUME_TXT = b"""Selina Akter
Email: selina.akter@example.com
Phone: +880 1712 000111

Computer Science graduate, CGPA 3.60/4.00, IELTS 6.5 overall.
Two years as a data analyst. Budget around 13,000 GBP per year.
"""

_RESUME_LINES = [
    "Selina Akter",
    "Email: selina.akter@example.com",
    "Phone: +880 1712 000111",
    "Computer Science graduate, CGPA 3.60/4.00, IELTS 6.5 overall.",
    "Two years as a data analyst. Budget around 13,000 GBP per year.",
]


def _make_docx_bytes(lines: list[str]) -> bytes:
    from docx import Document

    document = Document()
    for line in lines:
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


RESUME_DOCX = _make_docx_bytes(_RESUME_LINES)


# ── shared fakes ──


class _FakeResult:
    def __init__(
        self, rows: list[Any] | None = None, rowcount: int = 0, scalar: Any = None
    ) -> None:
        self._rows = rows or []
        self.rowcount = rowcount
        self._scalar = scalar

    def all(self) -> list[Any]:
        return self._rows

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def one(self) -> Any:
        if not self._rows:
            raise AssertionError("_FakeResult.one() called with no configured rows")
        return self._rows[0]

    def scalar_one(self) -> Any:
        return self._scalar


class _FakeEngine:
    def __init__(self, results: dict[Any, _FakeResult] | None = None) -> None:
        self.results = results or {}
        self.log: list[tuple[Any, dict[str, Any] | None]] = []
        self.committed: list[bool] = []

    def _conn(self) -> Any:
        engine = self

        class _Conn:
            async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
                engine.log.append((stmt, params))
                return engine.results.get(stmt, _FakeResult())

        return _Conn()

    @asynccontextmanager
    async def connect(self) -> Any:
        yield self._conn()

    @asynccontextmanager
    async def begin(self) -> Any:
        try:
            yield self._conn()
        except BaseException:
            self.committed.append(False)
            raise
        self.committed.append(True)


# every bulk_upload/add_documents call inserts a staging row and reads back
# created_at via .one() -- bundle this default into every engine that exercises
# _stage_documents so individual tests don't have to repeat it.
def _new_engine(extra: dict[Any, _FakeResult] | None = None) -> _FakeEngine:
    results: dict[Any, _FakeResult] = {
        alumni_intake._INSERT_STAGING: _FakeResult(
            rows=[SimpleNamespace(created_at=datetime(2026, 7, 17))]
        ),
    }
    if extra:
        results.update(extra)
    return _FakeEngine(results)


# the default canned pass-3 merge response for tests that don't care about
# merge specifics -- every field empty/unsourced, never touches the LLM's
# actual reasoning since _SELECT_DOCS_FOR_BATCH defaults to no rows anyway
# (merge_documents() short-circuits before calling the LLM at all when
# there are no successfully-extracted documents to merge).
_DEFAULT_MERGE_RESULT = _AiMergeResult(
    bundle=_BundleResult(),
    english_test=_EnglishTestResult(),
    alumni_moi_accepted=_SourcedBool(),
    alumni_english_requirement_waived=_SourcedBool(),
    alumni_nationality=_SourcedString(),
    alumni_current_residence_country=_SourcedString(),
    alumni_work_experience_years=_SourcedInt(),
    alumni_publications_count=_SourcedInt(),
    alumni_got_scholarship=_SourcedBool(),
    alumni_scholarship_amount=_SourcedInt(),
)


class _FakeLLM:
    """Dispatches on the requested schema; records every prompt it is given.

    detected_names_by_call: names returned for each successive DetectedNames
    request, in call order (one call per document in _stage_documents'
    stage 2) -- popped left-to-right; an exhausted/omitted queue returns
    [] (i.e. "the LLM found nothing new in this document")."""

    model = "fake-model"

    def __init__(
        self,
        merge_result: _AiMergeResult | None = None,
        detected_names_by_call: list[list[str]] | None = None,
    ) -> None:
        self.merge_result = merge_result or _DEFAULT_MERGE_RESULT
        self.calls: list[dict[str, Any]] = []
        self.extraction_raises: Exception | None = None
        self.merge_raises: Exception | None = None
        self.names_raises: Exception | None = None
        self._detected_names_by_call = list(detected_names_by_call or [])

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema.__name__})
        if schema is DocumentExtraction:
            if self.extraction_raises is not None:
                raise self.extraction_raises
            return DocumentExtraction(
                document_type="cv",
                alumni_previous_major="Computer Science",
                alumni_cgpa=3.6,
                alumni_english_test_type="ielts",
                alumni_english_test_score=6.5,
                alumni_work_experience_years=2,
            )
        if schema is _AiMergeResult:
            if self.merge_raises is not None:
                raise self.merge_raises
            return self.merge_result
        if schema is DetectedNames:
            if self.names_raises is not None:
                raise self.names_raises
            names = self._detected_names_by_call.pop(0) if self._detected_names_by_call else []
            return DetectedNames(names=names)
        raise AssertionError(f"unexpected schema {schema}")


def _patch_llm(
    monkeypatch: pytest.MonkeyPatch, llm: _FakeLLM, module: str = "app.services.alumni_intake"
) -> None:
    monkeypatch.setattr(f"{module}.get_structured_llm", lambda settings: llm)
    # alumni_intake._get_shared_llm (2026-10) caches the FIRST real LLM it
    # builds for the rest of this process's lifetime (see its own
    # docstring) -- without resetting this module-level cache too, a
    # fake LLM installed by an earlier test in this same pytest process
    # would keep being silently reused here instead of this call's own
    # llm/get_structured_llm patch ever actually running.
    monkeypatch.setattr(f"{module}._shared_llm", None)


CONFIRMED = ConfirmedProfile(
    alumni_previous_major="Computer Science",
    alumni_previous_degree_level="Bachelors",
    alumni_cgpa=3.6,
    alumni_grade_descriptor="First Class",
    alumni_nationality="Nigerian",
    alumni_english_test_type="ielts",
    alumni_english_test_score=6.5,
    alumni_work_experience_years=2,
    alumni_visa_rejection_history=["Canada"],
)

OUTCOME = OutcomeRequest(
    master_university_id="uni-x",
    enrolled_course="MSc Data Science",
    intake="September 2026",
    degree_level="masters",
)


def _batch_row(
    batch_id: str = "bat-abc123",
    review_status: str = "reviewed",
    confirmed: dict[str, Any] | None = None,
    alumni_id: str | None = None,
    filename_key_hash: str | None = None,
    has_late_append: bool = False,
    ai_merged_profile: dict[str, Any] | None = None,
    ai_merge_error: str | None = None,
    stored_at: datetime | None = None,
    uploaded_by: str | None = None,
    uploaded_by_email: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        batch_id=batch_id,
        review_status=review_status,
        confirmed_profile=json.dumps(confirmed) if confirmed else None,
        filename_key_hash=filename_key_hash,
        has_late_append=has_late_append,
        alumni_id=alumni_id,
        ai_merged_profile=json.dumps(ai_merged_profile) if ai_merged_profile else None,
        ai_merge_error=ai_merge_error,
        created_at=datetime(2026, 7, 17),
        reviewed_at=None,
        stored_at=stored_at,
        uploaded_by=uploaded_by,
        uploaded_by_email=uploaded_by_email,
    )


def _doc_row(
    upload_id: str = "upl-doc1",
    batch_id: str = "bat-abc123",
    filename: str = "resume.txt",
    profile: dict[str, Any] | None = None,
    error: str | None = None,
    doc_index: int = 0,
    mismatch: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        upload_id=upload_id,
        batch_id=batch_id,
        original_filename=filename,
        pii_redactions=5,
        extracted_profile=json.dumps(profile) if profile is not None else None,
        extraction_error=error,
        filename_key_mismatch=mismatch,
        doc_index=doc_index,
        created_at=datetime(2026, 7, 17),
    )


# ── bulk upload: one call = one batch, pass 1 before pass 2 ──


def test_bulk_upload_pass2_extraction_llm_never_sees_raw_pii(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scoped to PASS 2 (structured extraction over redacted_text) -- the
    separate stage-2 name-detection LLM call is a deliberate exception to
    this and is asserted the OTHER way in
    test_stage_two_name_detection_llm_call_receives_raw_unredacted_text
    below: it has to see raw text to find names in it, that's inherent to
    LLM-based detection, not a bug in this test's invariant."""
    llm = _FakeLLM()
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    result = asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    assert result.batch_id is not None
    assert result.documents[0].pii_redactions >= 3
    # PASS 2's input is PASS 1's output: identifiers gone, placeholders present
    extraction_prompt = next(c for c in llm.calls if c["schema"] == "DocumentExtraction")["user"]
    assert "selina.akter@example.com" not in extraction_prompt
    assert "selina" not in extraction_prompt.lower()
    assert "1712" not in extraction_prompt
    # the labeled Email:/Phone: lines were redacted, the header name replaced
    assert "Email: [REDACTED]" in extraction_prompt
    assert "[NAME]" in extraction_prompt
    # the profile facts still reach the LLM
    assert "3.60/4.00" in extraction_prompt
    assert "IELTS 6.5" in extraction_prompt


def test_stage_two_name_detection_llm_call_receives_raw_unredacted_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The intentional exception to the invariant above: detect_names_llm()
    has to see the document's raw, pre-redaction text to find names in it --
    there is no other way to LLM-detect a name before anything is redacted.
    Only PASS 2 (structured extraction) is guaranteed redacted-text-only."""
    llm = _FakeLLM()
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    names_prompt = next(c for c in llm.calls if c["schema"] == "DetectedNames")["user"]
    assert "selina.akter@example.com" in names_prompt


def test_bulk_upload_persists_only_redacted_text(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()

    asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    insert_params = next(p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING)
    stored_text = insert_params["redacted_text"]
    assert "selina" not in stored_text.lower()
    assert "selina.akter@example.com" not in stored_text
    assert "[NAME]" in stored_text
    assert insert_params["pii_redactions"] >= 3


def test_bulk_upload_records_extraction_failure_and_keeps_the_upload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _FakeLLM()
    llm.extraction_raises = LLMRateLimitError("gemini rate limited (429)")
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    result = asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    doc = result.documents[0]
    assert doc.upload_id is not None  # review can proceed from a blank/partial merge
    assert doc.extraction_error is not None and "429" in doc.extraction_error
    assert doc.extracted_profile is None
    insert_params = next(p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING)
    assert insert_params["extraction_error"] == doc.extraction_error
    assert insert_params["extracted_profile"] is None


def test_bulk_upload_stages_unsupported_files_instead_of_rejecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every file gets a staging row now, success or failure -- nothing
    silently disappears from the batch."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()

    result = asyncio.run(
        bulk_upload(
            engine,  # type: ignore[arg-type]
            _SETTINGS,
            [("video.mp4", b"binary"), ("resume.txt", RESUME_TXT)],
        )
    )

    assert result.documents[0].upload_id is not None  # no longer None/dropped
    assert "only .pdf, .txt, .docx, .jpg, .jpeg, and .png" in (
        result.documents[0].extraction_error or ""
    )
    assert result.documents[1].upload_id is not None  # the good file still went through
    assert result.documents[1].extraction_error is None

    inserts = [p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING]
    assert inserts[0]["redacted_text"] is None
    assert inserts[1]["redacted_text"] is not None
    assert inserts[0]["batch_id"] == inserts[1]["batch_id"] == result.batch_id
    assert [p["doc_index"] for p in inserts] == [0, 1]


def test_bulk_upload_oversized_file_gets_a_row_too(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_llm(monkeypatch, _FakeLLM())

    def fail_if_called(*args: object, **kwargs: object) -> str:
        raise AssertionError("extract_document_text should not run for an oversized file")

    monkeypatch.setattr("app.services.alumni_intake.extract_document_text", fail_if_called)
    engine = _new_engine()
    big_file = b"x" * (alumni_intake.MAX_DOCUMENT_BYTES + 1)

    result = asyncio.run(bulk_upload(engine, _SETTINGS, [("huge.pdf", big_file)]))  # type: ignore[arg-type]

    doc = result.documents[0]
    assert doc.upload_id is not None
    assert "bytes" in (doc.extraction_error or "")
    assert doc.extracted_profile is None
    insert_params = next(p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING)
    assert insert_params["redacted_text"] is None


# ── ZIP-based bulk upload (2026-08-16): one ZIP = one student's full
# document folder = one new batch, unzipped server-side into the exact
# same (filename, bytes) list bulk_upload() already takes ──


def _make_aes_encrypted_zip(entries: dict[str, bytes], password: str) -> bytes:
    buf = io.BytesIO()
    with pyzipper.AESZipFile(
        buf, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES
    ) as zf:
        zf.setpassword(password.encode("utf-8"))
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_bulk_upload_zip_creates_one_batch_with_prefixed_filenames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real multi-file ZIP: one new batch, every entry staged as its own
    real row, with the zip's own name folded into each document's
    filename so staff can tell which batch came from which zip."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()
    zip_bytes = _make_zip(
        {
            "cv.txt": b"Computer Science graduate, CGPA 3.6.",
            "certificate.txt": b"Awarded to a student in good standing.",
        }
    )

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
            engine, _SETTINGS, "Rahim_Chowdhury.zip", zip_bytes
        )
    )

    assert result.batch_id is not None
    assert len(result.documents) == 2
    filenames = {doc.original_filename for doc in result.documents}
    assert filenames == {
        "[Rahim_Chowdhury.zip] cv.txt",
        "[Rahim_Chowdhury.zip] certificate.txt",
    }
    # bulk_upload()/_stage_documents() ran completely unchanged -- both
    # files staged as real INSERT_STAGING rows in the same one batch,
    # exactly like any other bulk_upload() call
    insert_calls = [p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING]
    assert len(insert_calls) == 2
    assert len({p["batch_id"] for p in insert_calls}) == 1


def test_bulk_upload_zip_rejects_a_declared_zip_bomb_before_decompression() -> None:
    """A real, highly-compressible entry declaring 150MB uncompressed
    (compresses to ~150KB actual bytes on disk -- a genuine zip-bomb
    shape, not simulated) must be rejected from its DECLARED size alone,
    read from the zip's own central directory metadata, before any
    decompression is ever attempted."""
    zip_bytes = _make_zip({"bomb.txt": b"A" * 150_000_000})
    assert len(zip_bytes) < alumni_intake.MAX_ZIP_BYTES  # the zip file itself is small

    engine = _new_engine()
    with pytest.raises(alumni_intake.ZipContentTooLargeError):
        asyncio.run(
            alumni_intake.bulk_upload_zip(engine, _SETTINGS, "bomb.zip", zip_bytes)  # type: ignore[arg-type]
        )

    assert engine.log == []  # rejected before ever touching the database


def test_bulk_upload_zip_rejects_a_path_traversal_entry_name() -> None:
    zip_bytes = _make_zip({"../../etc/passwd": b"malicious"})

    engine = _new_engine()
    with pytest.raises(alumni_intake.UnsafeZipEntryError):
        asyncio.run(
            alumni_intake.bulk_upload_zip(engine, _SETTINGS, "evil.zip", zip_bytes)  # type: ignore[arg-type]
        )

    assert engine.log == []


def test_bulk_upload_zip_rejects_a_corrupt_zip_file() -> None:
    engine = _new_engine()
    with pytest.raises(alumni_intake.InvalidZipError):
        asyncio.run(
            alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
                engine, _SETTINGS, "corrupt.zip", b"not a real zip file"
            )
        )

    assert engine.log == []


def test_bulk_upload_zip_rejects_too_many_entries() -> None:
    zip_bytes = _make_zip(
        {f"file{i}.txt": b"x" for i in range(alumni_intake.MAX_FILES_PER_ZIP + 1)}
    )

    engine = _new_engine()
    with pytest.raises(alumni_intake.TooManyZipEntriesError):
        asyncio.run(
            alumni_intake.bulk_upload_zip(engine, _SETTINGS, "many.zip", zip_bytes)  # type: ignore[arg-type]
        )

    assert engine.log == []


def test_bulk_upload_zip_rejects_an_oversized_zip_file() -> None:
    engine = _new_engine()
    with pytest.raises(alumni_intake.ZipTooLargeError):
        asyncio.run(
            alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
                engine, _SETTINGS, "huge.zip", b"x" * (alumni_intake.MAX_ZIP_BYTES + 1)
            )
        )

    assert engine.log == []


# ── Bug 1 (2026-08-16): archive.read() failures inside _extract_zip_entries
# -- encrypted/corrupted/unsupported-compression entries -- must be
# isolated per-entry, never crash the whole request. zipfile.ZipFile.read
# is monkeypatched per-entry to raise the REAL exception types confirmed
# during investigation (RuntimeError for encrypted, BadZipFile for a CRC
# mismatch, NotImplementedError for an unsupported compression method) --
# these are genuine zipfile behaviors, not invented for the test. ──


def _patch_zip_read_to_fail_for(
    monkeypatch: pytest.MonkeyPatch, failures: dict[str, Exception]
) -> None:
    # Patches pyzipper.AESZipFile, not zipfile.ZipFile -- _extract_zip_entries
    # (app/services/alumni_intake.py) switched to pyzipper 2026-10 so it can
    # read AES-encrypted zip ARCHIVES (zipfile can't decrypt those at all,
    # even with the right password); pyzipper.AESZipFile is the class
    # actually instantiated now, a plain unencrypted-zip read path included.
    real_read = pyzipper.AESZipFile.read

    def fake_read(
        self: pyzipper.AESZipFile, name: object, *args: object, **kwargs: object
    ) -> bytes:
        # pyzipper.ZipInfo, not zipfile.ZipInfo -- pyzipper vendors its own
        # full fork (AESZipInfo doesn't inherit from the stdlib class at
        # all), so the stdlib isinstance check silently always took the
        # getinfo() branch below, passing it a ZipInfo OBJECT instead of a
        # filename string -- getinfo() then failed with its own confusing
        # "There is no item named <AESZipInfo ...> in the archive".
        info = name if isinstance(name, pyzipper.ZipInfo) else self.getinfo(name)  # type: ignore[arg-type]
        if info.filename in failures:
            raise failures[info.filename]
        return real_read(self, name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pyzipper.AESZipFile, "read", fake_read)


def test_bulk_upload_zip_isolates_an_encrypted_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A password-protected entry raises RuntimeError from
    zipfile.ZipFile.read() (real-confirmed during investigation, not
    guessed) -- must be skipped, not crash the request."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()
    zip_bytes = _make_zip({"cv.txt": b"Computer Science graduate.", "locked.pdf": b"placeholder"})
    _patch_zip_read_to_fail_for(
        monkeypatch,
        {
            "locked.pdf": RuntimeError(
                "File 'locked.pdf' is encrypted, password required for extraction"
            )
        },
    )

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(engine, _SETTINGS, "batch.zip", zip_bytes)  # type: ignore[arg-type]
    )

    assert len(result.documents) == 1
    assert result.documents[0].original_filename == "[batch.zip] cv.txt"
    assert len(result.skipped_entries) == 1
    assert result.skipped_entries[0].filename == "locked.pdf"
    assert "encrypted" in result.skipped_entries[0].reason.lower()


def test_bulk_upload_zip_isolates_a_corrupted_deflate_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CRC-32 mismatch (corrupted compressed data) raises
    zipfile.BadZipFile from .read() -- a real, distinct zipfile behavior
    from the archive-open-time BadZipFile this module already catches
    elsewhere; this one fires per-entry, mid-read."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()
    zip_bytes = _make_zip({"cv.txt": b"Computer Science graduate.", "corrupt.pdf": b"placeholder"})
    _patch_zip_read_to_fail_for(
        monkeypatch, {"corrupt.pdf": zipfile.BadZipFile("Bad CRC-32 for file 'corrupt.pdf'")}
    )

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(engine, _SETTINGS, "batch.zip", zip_bytes)  # type: ignore[arg-type]
    )

    assert len(result.documents) == 1
    assert len(result.skipped_entries) == 1
    assert result.skipped_entries[0].filename == "corrupt.pdf"
    assert "CRC" in result.skipped_entries[0].reason


def test_bulk_upload_zip_isolates_an_unsupported_compression_method_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An entry using a compression method zipfile doesn't implement (e.g.
    AES/method 99, or a codec not built into the stdlib) raises
    NotImplementedError from .read()."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()
    zip_bytes = _make_zip({"cv.txt": b"Computer Science graduate.", "weird.pdf": b"placeholder"})
    _patch_zip_read_to_fail_for(
        monkeypatch, {"weird.pdf": NotImplementedError("compression type 99")}
    )

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(engine, _SETTINGS, "batch.zip", zip_bytes)  # type: ignore[arg-type]
    )

    assert len(result.documents) == 1
    assert len(result.skipped_entries) == 1
    assert result.skipped_entries[0].filename == "weird.pdf"
    assert "compression type 99" in result.skipped_entries[0].reason


def test_bulk_upload_zip_rejects_when_every_entry_fails_to_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing real to stage -- a dedicated error, never a silently empty
    batch; confirmed via engine.log == [] that no batch/staging row is
    ever created."""
    engine = _new_engine()
    zip_bytes = _make_zip({"locked1.pdf": b"a", "locked2.pdf": b"b"})
    _patch_zip_read_to_fail_for(
        monkeypatch,
        {
            "locked1.pdf": RuntimeError("encrypted, password required"),
            "locked2.pdf": RuntimeError("encrypted, password required"),
        },
    )

    with pytest.raises(alumni_intake.NoReadableZipEntriesError):
        asyncio.run(
            alumni_intake.bulk_upload_zip(engine, _SETTINGS, "all-bad.zip", zip_bytes)  # type: ignore[arg-type]
        )

    assert engine.log == []


def test_bulk_upload_zip_mix_of_readable_and_unreadable_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real, multi-entry mix: readable entries process normally, each
    unreadable one appears in the skip summary with its own filename and
    reason -- neither category disturbs the other."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()
    zip_bytes = _make_zip(
        {
            "cv.txt": b"Computer Science graduate.",
            "certificate.txt": b"Awarded to a student in good standing.",
            "locked.pdf": b"placeholder",
            "corrupt.pdf": b"placeholder",
        }
    )
    _patch_zip_read_to_fail_for(
        monkeypatch,
        {
            "locked.pdf": RuntimeError("encrypted, password required"),
            "corrupt.pdf": zipfile.BadZipFile("Bad CRC-32 for file 'corrupt.pdf'"),
        },
    )

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(engine, _SETTINGS, "mixed.zip", zip_bytes)  # type: ignore[arg-type]
    )

    assert len(result.documents) == 2
    filenames = {doc.original_filename for doc in result.documents}
    assert filenames == {"[mixed.zip] cv.txt", "[mixed.zip] certificate.txt"}
    skipped_names = {entry.filename for entry in result.skipped_entries}
    assert skipped_names == {"locked.pdf", "corrupt.pdf"}


# ── Bug 2 (2026-08-16): Stage 3's extract_profile() catch used to only
# catch LLMRateLimitError -- any OTHER real exception crashed the rest of
# the batch, even though earlier documents' rows had already committed
# independently. Each test below simulates ONE document (out of three)
# failing in a different real way, confirming its siblings (before AND
# after it in processing order) are unaffected. ──


class _FailOnceExtractionLLM:
    """Raises `exc` for the ONE extract_profile() call whose input
    contains `fail_marker`; every other DocumentExtraction call succeeds
    normally -- isolates exactly one document's failure within a
    multi-document batch, regardless of its position."""

    model = "fake-model"

    def __init__(self, fail_marker: str, exc: Exception) -> None:
        self._fail_marker = fail_marker
        self._exc = exc
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema.__name__})
        if schema is DocumentExtraction:
            if self._fail_marker in user:
                raise self._exc
            return DocumentExtraction(document_type="cv", alumni_previous_major="Computer Science")
        if schema is DetectedNames:
            return DetectedNames(names=[])
        if schema is _AiMergeResult:
            return _DEFAULT_MERGE_RESULT
        raise AssertionError(f"unexpected schema {schema}")


def _three_document_files() -> list[tuple[str, bytes]]:
    return [
        ("first.txt", b"FIRST_MARKER Computer Science graduate, first in the batch."),
        ("middle.txt", b"MIDDLE_MARKER Business Administration graduate, the one that fails."),
        ("last.txt", b"LAST_MARKER Physics graduate, last in the batch."),
    ]


def test_bulk_upload_isolates_llm_rate_limit_error_mid_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Existing behavior -- confirmed still working after broadening the
    except clause."""
    llm = _FailOnceExtractionLLM(
        "MIDDLE_MARKER", LLMRateLimitError("gemini rate limited (429): quota exceeded")
    )
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    result = asyncio.run(bulk_upload(engine, _SETTINGS, _three_document_files()))  # type: ignore[arg-type]

    assert len(result.documents) == 3
    assert result.documents[0].extraction_error is None  # before the failure
    assert result.documents[1].extraction_error is not None
    assert "429" in result.documents[1].extraction_error
    assert result.documents[2].extraction_error is None  # after the failure


def test_bulk_upload_isolates_a_non_rate_limit_api_error_mid_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real gap this fix closes: a non-rate-limit genai_errors.APIError
    is re-raised as-is by llm.py (confirmed during investigation) -- a
    plain exception stands in for it here since only its NOT being
    LLMRateLimitError matters for this test."""
    llm = _FailOnceExtractionLLM(
        "MIDDLE_MARKER", RuntimeError("gemini call failed (500 INTERNAL): simulated server error")
    )
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    result = asyncio.run(bulk_upload(engine, _SETTINGS, _three_document_files()))  # type: ignore[arg-type]

    assert len(result.documents) == 3
    assert result.documents[0].extraction_error is None
    assert result.documents[1].extraction_error is not None
    assert "500 INTERNAL" in result.documents[1].extraction_error
    assert result.documents[2].extraction_error is None


def test_bulk_upload_isolates_llm_output_error_mid_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLMOutputError (schema-conformance failure) -- explicitly documented
    in llm.py as "not transient... must surface immediately", distinct
    from LLMRateLimitError, and previously uncaught by Stage 3."""
    llm = _FailOnceExtractionLLM(
        "MIDDLE_MARKER", LLMOutputError("gemini returned no parsed DocumentExtraction output")
    )
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    result = asyncio.run(bulk_upload(engine, _SETTINGS, _three_document_files()))  # type: ignore[arg-type]

    assert len(result.documents) == 3
    assert result.documents[0].extraction_error is None
    assert result.documents[1].extraction_error is not None
    assert "no parsed" in result.documents[1].extraction_error
    assert result.documents[2].extraction_error is None


# ── Combined + concurrency scenarios: both real bugs at once, and the
# real Promise.allSettled-shaped concurrent multi-ZIP upload pattern ──


def test_bulk_upload_zip_combined_unreadable_entry_and_extraction_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One ZIP, both bugs' failure modes AND normal successes, all
    together -- confirms the final result correctly reflects every
    category with zero crash anywhere in the combined path."""
    llm = _FailOnceExtractionLLM(
        "FAILING_DOC_MARKER", RuntimeError("gemini call failed (503): simulated overload")
    )
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()
    zip_bytes = _make_zip(
        {
            "good1.txt": b"GOOD_ONE Computer Science graduate.",
            "failing.txt": b"FAILING_DOC_MARKER Business Administration graduate.",
            "good2.txt": b"GOOD_TWO Physics graduate.",
            "unreadable.pdf": b"placeholder",
        }
    )
    _patch_zip_read_to_fail_for(
        monkeypatch, {"unreadable.pdf": RuntimeError("encrypted, password required")}
    )

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(engine, _SETTINGS, "combined.zip", zip_bytes)  # type: ignore[arg-type]
    )

    assert len(result.documents) == 3  # unreadable.pdf never reaches here at all
    by_name = {d.original_filename: d for d in result.documents}
    assert by_name["[combined.zip] good1.txt"].extraction_error is None
    assert by_name["[combined.zip] good2.txt"].extraction_error is None
    failing_doc = by_name["[combined.zip] failing.txt"]
    assert failing_doc.extraction_error is not None and "503" in failing_doc.extraction_error

    assert len(result.skipped_entries) == 1
    assert result.skipped_entries[0].filename == "unreadable.pdf"


def test_bulk_upload_zip_concurrent_uploads_each_resolve_independently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mirrors the real frontend exactly: several bulk_upload_zip() calls
    fire concurrently (Promise.allSettled's real concurrency shape, not
    simulated) -- one clean ZIP, one hitting Bug 2's failure mode, one
    hitting Bug 1's -- confirms each resolves correctly, independently of
    the others."""
    llm = _FailOnceExtractionLLM("BUG2_MARKER", RuntimeError("gemini call failed (500): simulated"))
    _patch_llm(monkeypatch, llm)
    _patch_zip_read_to_fail_for(
        monkeypatch, {"unreadable.pdf": RuntimeError("encrypted, password required")}
    )

    clean_zip = _make_zip({"cv.txt": b"A clean student, Computer Science."})
    bug2_zip = _make_zip({"cv.txt": b"BUG2_MARKER A business student."})
    bug1_zip = _make_zip({"cv.txt": b"Another clean student.", "unreadable.pdf": b"x"})

    async def run_all() -> tuple[Any, Any, Any]:
        engines = [_new_engine(), _new_engine(), _new_engine()]
        return await asyncio.gather(
            alumni_intake.bulk_upload_zip(engines[0], _SETTINGS, "clean.zip", clean_zip),
            alumni_intake.bulk_upload_zip(engines[1], _SETTINGS, "bug2.zip", bug2_zip),
            alumni_intake.bulk_upload_zip(engines[2], _SETTINGS, "bug1.zip", bug1_zip),
        )

    clean_result, bug2_result, bug1_result = asyncio.run(run_all())  # type: ignore[arg-type]

    assert len(clean_result.documents) == 1
    assert clean_result.documents[0].extraction_error is None
    assert clean_result.skipped_entries == []

    assert len(bug2_result.documents) == 1
    assert bug2_result.documents[0].extraction_error is not None
    assert "500" in bug2_result.documents[0].extraction_error
    assert bug2_result.skipped_entries == []

    assert len(bug1_result.documents) == 1
    assert bug1_result.documents[0].extraction_error is None
    assert len(bug1_result.skipped_entries) == 1
    assert bug1_result.skipped_entries[0].filename == "unreadable.pdf"


# ── zip-archive password protection (2026-10): a real admin incident -- a
# zip tool AES-encrypting the WHOLE archive before upload, for transfer
# safety, not the stdlib zipfile module's legacy ZipCrypto. Real, not
# mocked: built with pyzipper.AESZipFile exactly like a real zip tool
# would, read back through the real _extract_zip_entries/bulk_upload_zip
# path -- this is the actual mechanism, not a simulation of it. ──


def test_bulk_upload_zip_reads_an_aes_encrypted_archive_with_the_right_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()
    zip_bytes = _make_aes_encrypted_zip(
        {"cv.txt": b"Computer Science graduate, CGPA 3.8."}, password="hunter2"
    )

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
            engine, _SETTINGS, "protected.zip", zip_bytes, password="hunter2"
        )
    )

    assert len(result.documents) == 1
    assert result.documents[0].extraction_error is None
    assert result.skipped_entries == []


def test_bulk_upload_zip_aes_encrypted_archive_with_wrong_password_rejects_the_whole_zip() -> None:
    """Matches the existing every-entry-fails contract
    (test_bulk_upload_zip_rejects_when_every_entry_fails_to_read above) --
    a single-file zip where that one file fails to read means NOTHING
    real to stage, so this raises rather than returning a soft empty
    result."""
    zip_bytes = _make_aes_encrypted_zip({"cv.txt": b"A student profile."}, password="hunter2")

    with pytest.raises(alumni_intake.NoReadableZipEntriesError) as exc_info:
        asyncio.run(
            alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
                _new_engine(), _SETTINGS, "protected.zip", zip_bytes, password="wrong-password"
            )
        )
    assert "cv.txt" in str(exc_info.value)
    assert "password" in str(exc_info.value).lower()


def test_bulk_upload_zip_aes_encrypted_archive_with_no_password_given_rejects_the_whole_zip() -> (
    None
):
    zip_bytes = _make_aes_encrypted_zip({"cv.txt": b"A student profile."}, password="hunter2")

    with pytest.raises(alumni_intake.NoReadableZipEntriesError) as exc_info:
        asyncio.run(
            alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
                _new_engine(), _SETTINGS, "protected.zip", zip_bytes
            )
        )
    assert "cv.txt" in str(exc_info.value)


def test_bulk_upload_zip_unencrypted_archive_is_unaffected_by_a_password_being_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A password given for a zip that doesn't need one must be a no-op,
    not an error -- the default CRM password is tried on EVERY upload
    automatically, so the normal unprotected-zip case must stay completely
    unaffected by that."""
    _patch_llm(monkeypatch, _FakeLLM())
    zip_bytes = _make_zip({"cv.txt": b"A plain, unencrypted student profile."})

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
            _new_engine(), _SETTINGS, "plain.zip", zip_bytes, password="irrelevant-here"
        )
    )

    assert len(result.documents) == 1
    assert result.documents[0].extraction_error is None
    assert result.skipped_entries == []


def test_bulk_upload_zip_default_crm_password_applies_automatically_with_no_caller_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-10, real decision: no admin ever types a password in -- CRM
    exports use one fixed, CRM-wide convention
    (ALUMNI_DEFAULT_DOCUMENT_PASSWORD), applied automatically whenever the
    caller doesn't supply its own. This is the real path the admin UI
    exercises now; the explicit-password tests above cover the override
    case instead."""
    _patch_llm(monkeypatch, _FakeLLM())
    settings_with_default = _SETTINGS.model_copy(
        update={"alumni_default_document_password": "Mysecret1234"}
    )
    zip_bytes = _make_aes_encrypted_zip(
        {"cv.txt": b"Computer Science graduate, CGPA 3.8."}, password="Mysecret1234"
    )

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
            _new_engine(), settings_with_default, "crm-export.zip", zip_bytes
        )
    )

    assert len(result.documents) == 1
    assert result.documents[0].extraction_error is None
    assert result.skipped_entries == []


def test_bulk_upload_zip_an_explicit_password_overrides_the_configured_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    settings_with_default = _SETTINGS.model_copy(
        update={"alumni_default_document_password": "the-wrong-one"}
    )
    zip_bytes = _make_aes_encrypted_zip({"cv.txt": b"A student profile."}, password="the-real-one")

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
            _new_engine(), settings_with_default, "one-off.zip", zip_bytes, password="the-real-one"
        )
    )

    assert len(result.documents) == 1
    assert result.skipped_entries == []


def test_bulk_upload_zip_one_shared_password_unlocks_both_the_archive_and_a_pdf_inside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real reported workflow: the whole zip is AES-encrypted AND the
    PDF inside it is independently password-protected, both with the same
    one password the admin types once."""
    _patch_llm(monkeypatch, _FakeLLM())
    from pypdf import PdfReader, PdfWriter

    from tests.test_pdf_sources_smoke import _minimal_pdf

    plain_pdf = _minimal_pdf(["Computer Science graduate."])
    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(plain_pdf)).pages:
        writer.add_page(page)
    writer.encrypt(user_password="shared-pass", owner_password="shared-pass")
    pdf_buf = io.BytesIO()
    writer.write(pdf_buf)

    zip_bytes = _make_aes_encrypted_zip({"cv.pdf": pdf_buf.getvalue()}, password="shared-pass")

    result = asyncio.run(
        alumni_intake.bulk_upload_zip(  # type: ignore[arg-type]
            _new_engine(), _SETTINGS, "double-locked.zip", zip_bytes, password="shared-pass"
        )
    )

    assert len(result.documents) == 1
    assert result.skipped_entries == []
    assert result.documents[0].extraction_error is None


# ── /alumni/bulk-upload-zip route: moved off the request cycle (2026-10) ──
# The service function bulk_upload_zip() tested exhaustively above is
# completely unchanged; these cover the ROUTE's new enqueue-then-poll
# contract specifically (202 + attempt_id, staging the temp file, handing
# off to process_alumni_zip_upload.apply_async), mirroring test_universities
# .py's own test_scrape_enqueues_task_and_returns_202 pattern.


def test_bulk_upload_zip_route_enqueues_and_returns_202(monkeypatch: pytest.MonkeyPatch) -> None:
    processing_calls: list[str] = []
    enqueued: dict[str, object] = {}

    async def fake_set_processing(redis: object, attempt_id: str) -> None:
        processing_calls.append(attempt_id)

    async def fake_stage_temp_zip(settings: object, zip_bytes: bytes) -> str:
        assert zip_bytes == b"fake zip bytes"
        return "/app/storage/pdfs/tmp-alumni-zip-uploads/fake-token.zip"

    def fake_apply_async(args: list[object]) -> SimpleNamespace:
        enqueued["args"] = args
        return SimpleNamespace(id="task-fake")

    monkeypatch.setattr("app.services.upload_status.set_processing", fake_set_processing)
    monkeypatch.setattr(
        "app.api.routes.alumni.alumni_intake_service.stage_temp_zip", fake_stage_temp_zip
    )
    monkeypatch.setattr(
        "app.api.routes.alumni.process_alumni_zip_upload.apply_async", fake_apply_async
    )

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bulk-upload-zip",
            files={"file": ("students.zip", b"fake zip bytes", "application/zip")},
            data={"attempt_id": "attempt-123"},
        )

    assert response.status_code == 202
    assert response.json() == {"attempt_id": "attempt-123", "status": "processing"}
    assert processing_calls == ["attempt-123"]
    assert enqueued["args"] == [
        "attempt-123",
        "/app/storage/pdfs/tmp-alumni-zip-uploads/fake-token.zip",
        "students.zip",
        None,
        "usr-test-fixture01",
    ]


def test_bulk_upload_zip_route_requires_an_attempt_id() -> None:
    """Required now (was optional pre-2026-10) -- without one there is
    nothing for the frontend's primary wait to poll, unlike the old
    synchronous version where the response body alone was the result."""
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bulk-upload-zip",
            files={"file": ("students.zip", b"fake zip bytes", "application/zip")},
        )
    assert response.status_code == 422


def test_bulk_upload_zip_route_marks_failed_if_staging_the_temp_file_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A disk-write failure writing the shared temp file must still report
    through the same upload-status channel the frontend is about to start
    polling, not just raise a bare 500 with no status update."""
    failed_calls: list[tuple[str, str]] = []

    async def fake_set_processing(redis: object, attempt_id: str) -> None:
        pass

    async def fake_set_failed(redis: object, attempt_id: str, error: str) -> None:
        failed_calls.append((attempt_id, error))

    async def fake_stage_temp_zip(settings: object, zip_bytes: bytes) -> str:
        raise OSError("disk full")

    monkeypatch.setattr("app.services.upload_status.set_processing", fake_set_processing)
    monkeypatch.setattr("app.services.upload_status.set_failed", fake_set_failed)
    monkeypatch.setattr(
        "app.api.routes.alumni.alumni_intake_service.stage_temp_zip", fake_stage_temp_zip
    )

    with TestClient(app, raise_server_exceptions=False, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bulk-upload-zip",
            files={"file": ("students.zip", b"fake zip bytes", "application/zip")},
            data={"attempt_id": "attempt-456"},
        )

    assert response.status_code == 500
    assert failed_calls == [("attempt-456", "disk full")]


def test_bulk_upload_docx_gets_the_same_pii_strip_as_txt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DOCX text funnels through extract_document_text into the identical
    redact_pii() pass used for PDF/TXT — same regex, same name detection."""
    llm = _FakeLLM()
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    result = asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.docx", RESUME_DOCX)]))  # type: ignore[arg-type]

    assert result.documents[0].upload_id is not None
    assert result.documents[0].pii_redactions >= 3
    extraction_prompt = next(c for c in llm.calls if c["schema"] == "DocumentExtraction")["user"]
    assert "selina.akter@example.com" not in extraction_prompt
    assert "selina" not in extraction_prompt.lower()
    assert "1712" not in extraction_prompt
    assert "Email: [REDACTED]" in extraction_prompt
    assert "[NAME]" in extraction_prompt
    assert "3.60/4.00" in extraction_prompt
    assert "IELTS 6.5" in extraction_prompt


def test_bulk_upload_mints_one_batch_id_for_the_whole_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()

    result = asyncio.run(
        bulk_upload(
            engine,  # type: ignore[arg-type]
            _SETTINGS,
            [("cv.txt", RESUME_TXT), ("transcript.txt", RESUME_TXT), ("cert.txt", RESUME_TXT)],
        )
    )

    inserts = [p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING]
    assert len({p["batch_id"] for p in inserts}) == 1
    assert [p["doc_index"] for p in inserts] == [0, 1, 2]
    batch_inserts = [stmt for stmt, _ in engine.log if stmt is alumni_intake._INSERT_BATCH]
    assert len(batch_inserts) == 1
    assert len(result.documents) == 3


def test_bulk_upload_shares_names_across_documents_in_the_same_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cross-document name-leak: a recommendation letter opens 'To Whom
    It May Concern,' and never states the applicant's name as its own
    header, so redact_pii() on that ONE document alone finds nothing to
    anchor on. Uploaded together with the CV in the same bulk_upload call,
    the batch-wide shared-name pass must still catch it in the letter."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()

    cv = b"Shab Noor\n\nComputer Science graduate, CGPA 3.60/4.00.\n"
    recommendation_letter = (
        b"To Whom It May Concern,\n\n"
        b"I am writing to recommend Shab Noor for admission to your graduate program.\n"
        b"I have supervised Shab Noor for two years.\n"
    )

    asyncio.run(
        bulk_upload(
            engine,  # type: ignore[arg-type]
            _SETTINGS,
            [("cv.txt", cv), ("recommendation.txt", recommendation_letter)],
        )
    )

    inserts = [p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING]
    cv_text = inserts[0]["redacted_text"]
    letter_text = inserts[1]["redacted_text"]

    assert "Shab Noor" not in cv_text
    # the letter has no header/signature/D-O signal of its own to anchor on --
    # only the batch-wide shared list (from the CV) can catch this
    assert "Shab Noor" not in letter_text
    assert "recommend [NAME] for admission" in letter_text
    assert "supervised [NAME] for two years" in letter_text


# ── LLM-supplemented name detection (detect_names_llm, pii.py) ──


def test_bulk_upload_llm_supplement_catches_an_unphrased_reference_letter_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The actual production gap found this session: a standalone reference
    letter -- a batch of ONE document, no sibling to share a name from --
    phrased "This letter refers to X employment...". None of detect_names()'s
    four anchored patterns (header/relation/signature/certificate-sentence)
    match this sentence shape, so regex alone finds nothing here. The LLM
    supplement has no such pattern dependency and catches it directly."""
    llm = _FakeLLM(detected_names_by_call=[["Salvador Hafsat Abisoye"]])
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    letter = (
        b"To Whom It May Concern:\n\n"
        b"This letter refers to Salvador Hafsat Abisoye employment at KC Gaming "
        b"Networks Limited. Salvador was employed in May 2015 and works full "
        b"time.\n"
    )

    asyncio.run(
        bulk_upload(engine, _SETTINGS, [("reference_letter.txt", letter)])  # type: ignore[arg-type]
    )

    insert = next(p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING)
    redacted = insert["redacted_text"]
    assert "Salvador Hafsat Abisoye" not in redacted
    assert "Salvador" not in redacted
    assert "refers to [NAME] employment" in redacted


def test_bulk_upload_unions_regex_and_llm_detected_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regex anchors the header name; the LLM redundantly reports that same
    name PLUS a second, unanchored name mentioned only in prose. Both must
    end up redacted -- the two detectors' results are unioned, neither one
    replaces the other."""
    llm = _FakeLLM(detected_names_by_call=[["Shab Noor", "Karim Chowdhury"]])
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    doc = (
        b"Shab Noor\n\n"
        b"Computer Science graduate. Reference provided by Karim Chowdhury, "
        b"a former manager.\n"
    )

    asyncio.run(bulk_upload(engine, _SETTINGS, [("cv.txt", doc)]))  # type: ignore[arg-type]

    insert = next(p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING)
    redacted = insert["redacted_text"]
    assert "Shab Noor" not in redacted
    assert "Karim Chowdhury" not in redacted
    assert "provided by [NAME], a former manager" in redacted


def test_bulk_upload_falls_back_to_regex_when_llm_name_detection_fails(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An LLM name-detection failure (rate limit, timeout, provider error)
    must not abort staging -- it degrades to regex-only detection for that
    document, and is logged so the failure isn't silently invisible."""
    llm = _FakeLLM()
    llm.names_raises = RuntimeError("llm provider unavailable")
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    doc = b"Shab Noor\n\nComputer Science graduate, CGPA 3.60/4.00.\n"

    with caplog.at_level(logging.WARNING, logger="app.services.alumni_intake"):
        result = asyncio.run(bulk_upload(engine, _SETTINGS, [("cv.txt", doc)]))  # type: ignore[arg-type]

    assert result.batch_id is not None
    insert = next(p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING)
    redacted = insert["redacted_text"]
    assert "Shab Noor" not in redacted  # regex's own header-name detection still worked
    assert any("LLM name detection failed" in record.message for record in caplog.records)


def test_bulk_upload_chunks_name_detection_to_catch_a_name_beyond_the_old_cutoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-08-16: chunking replaced a single call truncated at 25,000
    chars, which silently never saw a name stated only past that cutoff.
    Places a real name at ~char 31,200 -- within the SECOND chunk given
    CHUNK_SIZE=20_000/CHUNK_OVERLAP=500 (chunk 0 = [0, 20_000), chunk 1 =
    [19_500, 39_500)) -- scripts the fake LLM to only "detect" it on that
    specific call (chunk 0 and chunk 2 find nothing), and confirms it
    still reaches real redaction: proving a later chunk's results are
    used, not just the first chunk's."""
    llm = _FakeLLM(detected_names_by_call=[[], ["Fatima Rahman"], []])
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    filler_before = b"Lorem ipsum filler text. " * 1200  # ~31,200 chars
    filler_after = b"Lorem ipsum filler text. " * 1000  # ~26,000 chars
    doc = (
        filler_before + b"This letter refers to Fatima Rahman's employment history. " + filler_after
    )
    assert len(doc) > CHUNK_SIZE * 2  # spans at least 3 chunks

    result = asyncio.run(
        bulk_upload(engine, _SETTINGS, [("long_doc.txt", doc)])  # type: ignore[arg-type]
    )

    assert result.batch_id is not None
    names_calls = [c for c in llm.calls if c["schema"] == "DetectedNames"]
    assert len(names_calls) >= 3  # multiple chunks, not one truncated call

    insert = next(p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING)
    redacted = insert["redacted_text"]
    assert "Fatima Rahman" not in redacted
    assert "[NAME]" in redacted


def test_bulk_upload_keeps_partial_name_detection_when_one_chunk_fails(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A single chunk's LLM call failing must not discard every other
    chunk's real, already-detected names -- only that one chunk's span is
    unreached. Chunk 0 and chunk 2 (of 3) succeed with real names; chunk 1
    raises. Both real names must still reach redaction, and the failure
    must be visibly logged (chunk index + char range), never silently
    swallowed."""

    class _PartiallyFailingLLM:
        model = "fake-model"

        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
            self.calls.append({"system": system, "user": user, "schema": schema.__name__})
            call_index = len(self.calls) - 1
            if call_index == 1:
                raise RuntimeError("llm provider unavailable for this chunk")
            if call_index == 0:
                return DetectedNames(names=["Aisha Karim"])
            return DetectedNames(names=["Tanvir Hossain"])

    llm = _PartiallyFailingLLM()
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    # real-verified boundaries (CHUNK_SIZE=20_000/CHUNK_OVERLAP=500): chunk 0
    # = [0, 20_000), chunk 1 = [19_500, 39_500) (the one that fails), chunk 2
    # = [39_000, end) -- "Aisha Karim" sits at char 23 (chunk 0 only),
    # "Tanvir Hossain" at char ~42,568 (chunk 2 only, past chunk 1's range)
    filler_before = b"Lorem ipsum filler text. " * 1700
    doc = (
        b"This document mentions Aisha Karim early on. "
        + filler_before
        + b"This document mentions Tanvir Hossain later on. "
        + b"Lorem ipsum filler text. " * 500
    )
    assert len(doc) > CHUNK_SIZE * 2  # spans at least 3 chunks

    with caplog.at_level(logging.WARNING, logger="app.services.pii_llm"):
        result = asyncio.run(
            bulk_upload(engine, _SETTINGS, [("long_doc.txt", doc)])  # type: ignore[arg-type]
        )

    assert result.batch_id is not None
    warning = next(record for record in caplog.records if "chunk" in record.message.lower())
    assert "2/3" in warning.message  # chunk index 1 (0-based), logged 1-based

    insert = next(p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING)
    redacted = insert["redacted_text"]
    # both successfully-detected names (chunks 0 and 2) still reached redaction
    assert "Aisha Karim" not in redacted
    assert "Tanvir Hossain" not in redacted


def test_bulk_upload_shares_an_llm_detected_name_to_an_unanchored_sibling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A name the LLM detects in ONE document (no regex anchor of its own)
    must still be shared to a sibling document in the same batch that
    mentions it unanchored -- the batch-wide sharing mechanism doesn't care
    HOW a name was detected, only that it ends up in the shared list."""
    llm = _FakeLLM(detected_names_by_call=[["Salvador Hafsat Abisoye"], []])
    _patch_llm(monkeypatch, llm)
    engine = _new_engine()

    reference_letter = (
        b"To Whom It May Concern:\n\n"
        b"This letter refers to Salvador Hafsat Abisoye employment at KC Gaming "
        b"Networks Limited.\n"
    )
    # mentions the same name with no anchor of its own; its own LLM call
    # (the second queued response, []) finds nothing new here either -- only
    # the shared list built from the first document can save it
    sibling_note = (
        b"Additional note: Salvador previously completed an internship at the same firm.\n"
    )

    asyncio.run(
        bulk_upload(
            engine,  # type: ignore[arg-type]
            _SETTINGS,
            [("reference_letter.txt", reference_letter), ("note.txt", sibling_note)],
        )
    )

    inserts = [p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING]
    letter_text = inserts[0]["redacted_text"]
    note_text = inserts[1]["redacted_text"]

    assert "Salvador" not in letter_text
    assert "Salvador" not in note_text
    assert "[NAME] previously completed an internship" in note_text


def test_bulk_upload_flags_filename_mismatch_within_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CRM filename embeds the student's email; a second file with a
    DIFFERENT email prefix in the same batch is flagged (warning, not a
    block), and both stored filenames have the raw email stripped."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()

    result = asyncio.run(
        bulk_upload(
            engine,  # type: ignore[arg-type]
            _SETTINGS,
            [
                ("jane.doe@example.com_cv.txt", RESUME_TXT),
                ("john.roe@example.com_transcript.txt", RESUME_TXT),
            ],
        )
    )

    assert result.documents[0].filename_key_mismatch is False  # establishes the baseline
    assert result.documents[1].filename_key_mismatch is True  # different sender
    assert "jane.doe@example.com" not in result.documents[0].original_filename
    assert "john.roe@example.com" not in result.documents[1].original_filename
    assert "[EMAIL]" in result.documents[0].original_filename


def test_bulk_upload_does_not_flag_a_consistent_filename_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()

    result = asyncio.run(
        bulk_upload(
            engine,  # type: ignore[arg-type]
            _SETTINGS,
            [
                ("Jane.Doe@example.com_cv.txt", RESUME_TXT),
                ("jane.doe@example.com_transcript.txt", RESUME_TXT),
            ],
        )
    )

    assert result.documents[0].filename_key_mismatch is False
    assert result.documents[1].filename_key_mismatch is False


# ── pass 3: the AI merge runs once and is persisted, not recomputed on read ──


def test_run_and_persist_merge_excludes_failed_extractions_from_the_ai_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _FakeLLM()
    _patch_llm(monkeypatch, llm)
    engine = _FakeEngine(
        {
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(
                rows=[
                    _doc_row(
                        upload_id="upl-1",
                        filename="cv.pdf",
                        profile={"document_type": "cv", "alumni_cgpa": 3.6},
                        doc_index=0,
                    ),
                    _doc_row(
                        upload_id="upl-2",
                        filename="corrupt.pdf",
                        error="could not extract text from PDF: corrupt file",
                        doc_index=1,
                    ),
                ]
            ),
        }
    )

    asyncio.run(alumni_intake._run_and_persist_merge(engine, _SETTINGS, "bat-abc123"))

    merge_call = next(c for c in llm.calls if c["schema"] == "_AiMergeResult")
    assert "upl-1" in merge_call["user"]
    assert "upl-2" not in merge_call["user"]  # the failed document was never sent


def test_run_and_persist_merge_saves_the_merged_profile_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _FakeLLM(
        merge_result=_AiMergeResult(
            bundle=_BundleResult(alumni_cgpa=3.6, source_upload_ids=["upl-1"]),
            english_test=_EnglishTestResult(),
            alumni_moi_accepted=_SourcedBool(),
            alumni_english_requirement_waived=_SourcedBool(),
            alumni_nationality=_SourcedString(),
            alumni_current_residence_country=_SourcedString(),
            alumni_work_experience_years=_SourcedInt(),
            alumni_publications_count=_SourcedInt(),
            alumni_got_scholarship=_SourcedBool(),
            alumni_scholarship_amount=_SourcedInt(),
        )
    )
    _patch_llm(monkeypatch, llm)
    engine = _FakeEngine(
        {
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(
                rows=[
                    _doc_row(
                        upload_id="upl-1",
                        filename="cv.pdf",
                        profile={"document_type": "cv", "alumni_cgpa": 3.6},
                        doc_index=0,
                    )
                ]
            ),
        }
    )

    asyncio.run(alumni_intake._run_and_persist_merge(engine, _SETTINGS, "bat-abc123"))

    saved = next(p for stmt, p in engine.log if stmt is alumni_intake._SAVE_MERGE)
    saved_profile = json.loads(saved["ai_merged_profile"])
    assert saved_profile["profile"]["alumni_cgpa"] == 3.6
    assert not any(stmt is alumni_intake._SAVE_MERGE_ERROR for stmt, _ in engine.log)


def test_run_and_persist_merge_saves_an_error_when_the_llm_call_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _FakeLLM()
    llm.merge_raises = LLMRateLimitError("gemini rate limited (429)")
    _patch_llm(monkeypatch, llm)
    engine = _FakeEngine(
        {
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(
                rows=[
                    _doc_row(
                        upload_id="upl-1",
                        filename="cv.pdf",
                        profile={"document_type": "cv", "alumni_cgpa": 3.6},
                        doc_index=0,
                    )
                ]
            ),
        }
    )

    asyncio.run(alumni_intake._run_and_persist_merge(engine, _SETTINGS, "bat-abc123"))

    error_call = next(p for stmt, p in engine.log if stmt is alumni_intake._SAVE_MERGE_ERROR)
    assert "429" in error_call["ai_merge_error"]
    assert not any(stmt is alumni_intake._SAVE_MERGE for stmt, _ in engine.log)


def test_bulk_upload_persists_a_merge_error_without_failing_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transient merge failure must not lose an otherwise-successful
    bulk_upload — the batch and its staged documents still exist; only the
    merge is retried later (remerge_batch). _run_and_persist_merge does its
    own fresh SELECT of the batch's documents (matching the real DB, where
    that read would see the row bulk_upload just inserted); the fake here
    supplies that same successfully-extracted row directly so the merge's
    LLM call actually fires and hits merge_raises."""
    llm = _FakeLLM()
    llm.merge_raises = LLMRateLimitError("gemini rate limited (429)")
    _patch_llm(monkeypatch, llm)
    engine = _new_engine(
        {
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(
                rows=[
                    _doc_row(
                        upload_id="upl-1",
                        filename="resume.txt",
                        profile={"document_type": "cv", "alumni_cgpa": 3.6},
                        doc_index=0,
                    )
                ]
            ),
        }
    )

    result = asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    assert result.batch_id is not None
    assert result.documents[0].extraction_error is None  # extraction itself succeeded
    error_call = next(p for stmt, p in engine.log if stmt is alumni_intake._SAVE_MERGE_ERROR)
    assert "429" in error_call["ai_merge_error"]


def test_remerge_batch_reruns_and_persists(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _FakeLLM()
    _patch_llm(monkeypatch, llm)
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(review_status="pending_review", ai_merge_error="previous failure")]
            ),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(rows=[]),
        }
    )

    result = asyncio.run(remerge_batch(engine, _SETTINGS, "bat-abc123"))  # type: ignore[arg-type]

    assert any(stmt is alumni_intake._SAVE_MERGE for stmt, _ in engine.log)
    assert result.batch_id == "bat-abc123"


def test_remerge_batch_unknown_id_raises() -> None:
    engine = _FakeEngine({alumni._SELECT_BATCH_STATUS: _FakeResult(rows=[])})

    with pytest.raises(BatchNotFoundError):
        asyncio.run(remerge_batch(engine, _SETTINGS, "bat-missing"))  # type: ignore[arg-type]


# ── add_documents: late files at any review stage ──


def test_add_documents_appends_to_the_open_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(review_status="pending_review")]
            ),
            alumni_intake._SELECT_NEXT_DOC_INDEX: _FakeResult(rows=[SimpleNamespace(next_index=2)]),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(rows=[]),
        }
    )

    asyncio.run(add_documents(engine, _SETTINGS, "bat-abc123", [("cert.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    insert_params = next(p for stmt, p in engine.log if stmt is alumni_intake._INSERT_STAGING)
    assert insert_params["batch_id"] == "bat-abc123"
    assert insert_params["doc_index"] == 2
    assert not any(stmt is alumni_intake._REOPEN_BATCH_FOR_REVIEW for stmt, _ in engine.log)


def test_add_documents_marks_has_late_append_when_batch_already_had_documents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The exact trigger: a batch that already had documents (next_index > 0)
    receives an append -- the new file(s) were never cross-checked against
    the earlier ones for name redaction, so this must be flagged permanently."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(review_status="pending_review")]
            ),
            alumni_intake._SELECT_NEXT_DOC_INDEX: _FakeResult(rows=[SimpleNamespace(next_index=2)]),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(rows=[]),
        }
    )

    asyncio.run(add_documents(engine, _SETTINGS, "bat-abc123", [("cert.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    marked = next(p for stmt, p in engine.log if stmt is alumni_intake._MARK_BATCH_HAS_LATE_APPEND)
    assert marked["batch_id"] == "bat-abc123"


def test_add_documents_does_not_mark_has_late_append_for_a_still_empty_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Appending to a batch that has ZERO documents so far (next_index == 0,
    e.g. bulk_upload was called with no files) isn't a late append -- there
    is nothing yet for these files to have failed to cross-check against."""
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(review_status="pending_review")]
            ),
            alumni_intake._SELECT_NEXT_DOC_INDEX: _FakeResult(rows=[SimpleNamespace(next_index=0)]),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(rows=[]),
        }
    )

    asyncio.run(add_documents(engine, _SETTINGS, "bat-abc123", [("cert.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    assert not any(stmt is alumni_intake._MARK_BATCH_HAS_LATE_APPEND for stmt, _ in engine.log)


def test_get_batch_surfaces_has_late_append_from_the_batch_row() -> None:
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(review_status="pending_review", has_late_append=True)]
            ),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(rows=[]),
        }
    )

    result = asyncio.run(get_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert result.has_late_append is True


def test_add_documents_reopens_a_reviewed_batch_without_clearing_confirmed_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(review_status="reviewed", confirmed=CONFIRMED.model_dump())]
            ),
            alumni_intake._SELECT_NEXT_DOC_INDEX: _FakeResult(rows=[SimpleNamespace(next_index=1)]),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(rows=[]),
        }
    )

    asyncio.run(add_documents(engine, _SETTINGS, "bat-abc123", [("cert.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    reopen = next(p for stmt, p in engine.log if stmt is alumni_intake._REOPEN_BATCH_FOR_REVIEW)
    assert reopen["batch_id"] == "bat-abc123"
    # confirmed_profile/alumni_id are batch columns _REOPEN_BATCH_FOR_REVIEW never touches
    assert "confirmed_profile" not in reopen


def test_add_documents_reopens_a_stored_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(review_status="stored", alumni_id="alm-existing")]
            ),
            alumni_intake._SELECT_NEXT_DOC_INDEX: _FakeResult(rows=[SimpleNamespace(next_index=1)]),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(rows=[]),
        }
    )

    asyncio.run(add_documents(engine, _SETTINGS, "bat-abc123", [("cert.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    reopen = next(p for stmt, p in engine.log if stmt is alumni_intake._REOPEN_BATCH_FOR_REVIEW)
    assert reopen["batch_id"] == "bat-abc123"


def test_add_documents_raises_not_found_for_unknown_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _new_engine()

    with pytest.raises(BatchNotFoundError):
        asyncio.run(add_documents(engine, _SETTINGS, "bat-missing", [("cert.txt", RESUME_TXT)]))  # type: ignore[arg-type]


# ── reading batches: PERSISTED merge, grouped correctly ──


def test_get_batch_lists_a_failed_document_and_reads_the_persisted_merge() -> None:
    """get_batch() never recomputes the merge -- it just reads
    ai_merged_profile off the batch row (persisted by bulk_upload/
    add_documents) and separately lists every document, including ones
    that failed extraction."""
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[
                    _batch_row(
                        review_status="pending_review",
                        ai_merged_profile={
                            "profile": {"alumni_cgpa": 3.6, "alumni_previous_major": "CS"},
                            "field_sources": {
                                "alumni_cgpa": {
                                    "sources": [
                                        {"upload_id": "upl-1", "original_filename": "cv.pdf"}
                                    ],
                                    "conflicting": False,
                                }
                            },
                        },
                    )
                ]
            ),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(
                rows=[
                    _doc_row(
                        upload_id="upl-1",
                        filename="cv.pdf",
                        profile={"alumni_cgpa": 3.6, "alumni_previous_major": "CS"},
                        doc_index=0,
                    ),
                    _doc_row(
                        upload_id="upl-2",
                        filename="certificate.pdf",
                        error="could not extract text from PDF: corrupt file",
                        doc_index=1,
                    ),
                ]
            ),
        }
    )

    result = asyncio.run(get_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert len(result.documents) == 2  # the failed document is still listed
    assert result.documents[1].extraction_error is not None
    assert result.documents[1].extracted_profile is None
    assert result.merged_profile["alumni_cgpa"] == 3.6
    assert result.field_sources["alumni_cgpa"].sources[0].original_filename == "cv.pdf"


def test_get_batch_with_no_merge_yet_returns_an_empty_profile_not_an_error() -> None:
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(review_status="pending_review", ai_merged_profile=None)]
            ),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(rows=[]),
        }
    )

    result = asyncio.run(get_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert result.merged_profile["alumni_cgpa"] is None
    assert result.field_sources["alumni_cgpa"].sources == []
    assert result.merge_error is None
    # Regression: field_sources must have one entry per field alumni_merge.py
    # actually merges (empty_field_sources()'s own field list), not a
    # hand-copied subset that can silently drift out of sync -- this batch
    # never had a successful merge, but StagedBatch.field_sources still
    # promises "one entry per merged_profile field, always" (see its own
    # docstring). alumni_english_requirement_waived/alumni_nationality/
    # alumni_current_residence_country were previously missing here.
    expected_fields = (
        alumni_merge._BUNDLE_FIELDS
        + alumni_merge._PAIRED_FIELDS
        + alumni_merge._INDEPENDENT_SCALAR_FIELDS
        + alumni_merge._LIST_UNION_FIELDS
    )
    assert set(result.field_sources.keys()) == set(expected_fields)
    for field in (
        "alumni_english_requirement_waived",
        "alumni_nationality",
        "alumni_current_residence_country",
    ):
        assert field in result.field_sources
        assert result.field_sources[field].sources == []
        assert result.field_sources[field].conflicting is False


def test_get_batch_surfaces_a_persisted_merge_error() -> None:
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[
                    _batch_row(
                        review_status="pending_review",
                        ai_merge_error="gemini rate limited (429)",
                    )
                ]
            ),
            alumni._SELECT_DOCS_FOR_BATCH: _FakeResult(rows=[]),
        }
    )

    result = asyncio.run(get_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert result.merge_error == "gemini rate limited (429)"


def test_list_pending_groups_documents_by_batch() -> None:
    engine = _FakeEngine(
        {
            alumni._SELECT_PENDING_BATCHES: _FakeResult(
                rows=[_batch_row(batch_id="bat-1"), _batch_row(batch_id="bat-2")]
            ),
            alumni._SELECT_PENDING_DOCS: _FakeResult(
                rows=[
                    _doc_row(upload_id="upl-1a", batch_id="bat-1", doc_index=0),
                    _doc_row(upload_id="upl-2a", batch_id="bat-2", doc_index=0),
                    _doc_row(upload_id="upl-1b", batch_id="bat-1", doc_index=1),
                ]
            ),
        }
    )

    result = asyncio.run(list_pending(engine))  # type: ignore[arg-type]

    by_id = {batch.batch_id: batch for batch in result}
    assert {doc.upload_id for doc in by_id["bat-1"].documents} == {"upl-1a", "upl-1b"}
    assert {doc.upload_id for doc in by_id["bat-2"].documents} == {"upl-2a"}


def test_list_stored_returns_only_stored_batches() -> None:
    engine = _FakeEngine(
        {
            alumni._SELECT_STORED_BATCHES: _FakeResult(
                rows=[_batch_row(batch_id="bat-1", review_status="stored", alumni_id="alm-1")]
            ),
            alumni._SELECT_STORED_DOCS: _FakeResult(
                rows=[_doc_row(upload_id="upl-1a", batch_id="bat-1")]
            ),
            alumni._SELECT_ALUMNI_OUTCOME: _FakeResult(
                rows=[
                    SimpleNamespace(
                        master_university_id="uni-x",
                        enrolled_course="MSc Data Science",
                        intake="September 2026",
                        degree_level="masters",
                    )
                ]
            ),
        }
    )

    [batch] = asyncio.run(list_stored(engine))  # type: ignore[arg-type]

    assert batch.review_status == "stored"
    assert batch.existing_outcome is not None
    assert batch.existing_outcome.enrolled_course == "MSc Data Science"


def test_count_profiles_returns_the_real_total() -> None:
    """Unlike list_stored's 20-row browsing window, count_profiles reports
    the actual alumni_profiles row count."""
    engine = _FakeEngine({alumni._COUNT_ALUMNI_PROFILES: _FakeResult(scalar=42)})

    result = asyncio.run(alumni.count_profiles(engine))  # type: ignore[arg-type]

    assert result == 42


# ── review ──


def test_save_review_rejects_pii_in_text_fields() -> None:
    profile = CONFIRMED.model_copy(
        update={"alumni_previous_major": "CS (ask selina.akter@example.com)"}
    )
    engine = _FakeEngine()

    with pytest.raises(PiiInInputError, match="confirmed profile"):
        asyncio.run(save_review(engine, "bat-abc123", profile))  # type: ignore[arg-type]

    assert engine.log == []  # nothing was written


def test_save_review_stores_the_confirmed_profile() -> None:
    engine = _FakeEngine(
        {
            alumni._SAVE_REVIEW: _FakeResult(rows=[SimpleNamespace(batch_id="bat-abc123")]),
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(confirmed=CONFIRMED.model_dump())]
            ),
        }
    )

    result = asyncio.run(save_review(engine, "bat-abc123", CONFIRMED))  # type: ignore[arg-type]

    saved = next(p for stmt, p in engine.log if stmt is alumni._SAVE_REVIEW)
    assert json.loads(saved["confirmed_profile"])["alumni_cgpa"] == 3.6
    assert result.review_status == "reviewed"


def test_confirmed_profile_has_no_pydantic_level_required_fields() -> None:
    """ConfirmedProfile itself still has no Field-level required/non-null
    override (unlike pre-34d98f3) -- every field can be left null at the
    model layer. The data-completeness gate restored below lives in
    save_review/map_outcome instead, since it needs cross-field OR-logic
    (cgpa-or-grade_descriptor, nationality-or-residence_country) that a
    plain Field constraint can't express."""
    profile = ConfirmedProfile()

    assert profile.alumni_previous_major is None
    assert profile.alumni_cgpa is None


def test_save_review_blocks_an_entirely_empty_profile() -> None:
    """Restores the required-field gate removed by commit 34d98f3
    (2026-07-18) -- an entirely empty profile is rejected, not saveable,
    and every unmet requirement is reported at once."""
    empty_profile = ConfirmedProfile()
    engine = _FakeEngine()

    with pytest.raises(MissingRequiredFieldsError) as exc_info:
        asyncio.run(save_review(engine, "bat-abc123", empty_profile))  # type: ignore[arg-type]

    assert exc_info.value.reasons == [
        "previous_major",
        "previous_degree_level",
        "cgpa_or_grade_descriptor",
        "nationality_or_residence_country",
    ]
    assert engine.log == []  # nothing was written


def test_save_review_succeeds_when_all_required_fields_present() -> None:
    engine = _FakeEngine(
        {
            alumni._SAVE_REVIEW: _FakeResult(rows=[SimpleNamespace(batch_id="bat-abc123")]),
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(confirmed=CONFIRMED.model_dump())]
            ),
        }
    )

    result = asyncio.run(save_review(engine, "bat-abc123", CONFIRMED))  # type: ignore[arg-type]

    assert result.review_status == "reviewed"


def test_save_review_blocks_when_previous_major_missing() -> None:
    profile = CONFIRMED.model_copy(update={"alumni_previous_major": None})
    engine = _FakeEngine()

    with pytest.raises(MissingRequiredFieldsError) as exc_info:
        asyncio.run(save_review(engine, "bat-abc123", profile))  # type: ignore[arg-type]

    assert exc_info.value.reasons == ["previous_major"]
    assert engine.log == []


def test_save_review_blocks_when_both_cgpa_and_grade_descriptor_missing() -> None:
    profile = CONFIRMED.model_copy(update={"alumni_cgpa": None, "alumni_grade_descriptor": None})
    engine = _FakeEngine()

    with pytest.raises(MissingRequiredFieldsError) as exc_info:
        asyncio.run(save_review(engine, "bat-abc123", profile))  # type: ignore[arg-type]

    assert exc_info.value.reasons == ["cgpa_or_grade_descriptor"]
    assert engine.log == []


def test_save_review_succeeds_with_only_grade_descriptor_no_cgpa() -> None:
    profile = CONFIRMED.model_copy(update={"alumni_cgpa": None})
    engine = _FakeEngine(
        {
            alumni._SAVE_REVIEW: _FakeResult(rows=[SimpleNamespace(batch_id="bat-abc123")]),
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(confirmed=profile.model_dump())]
            ),
        }
    )

    result = asyncio.run(save_review(engine, "bat-abc123", profile))  # type: ignore[arg-type]

    assert result.review_status == "reviewed"


def test_save_review_blocks_when_both_nationality_and_residence_country_missing() -> None:
    profile = CONFIRMED.model_copy(
        update={"alumni_nationality": None, "alumni_current_residence_country": None}
    )
    engine = _FakeEngine()

    with pytest.raises(MissingRequiredFieldsError) as exc_info:
        asyncio.run(save_review(engine, "bat-abc123", profile))  # type: ignore[arg-type]

    assert exc_info.value.reasons == ["nationality_or_residence_country"]
    assert engine.log == []


def test_save_review_succeeds_with_only_residence_country_no_nationality() -> None:
    profile = CONFIRMED.model_copy(
        update={"alumni_nationality": None, "alumni_current_residence_country": "United Kingdom"}
    )
    engine = _FakeEngine(
        {
            alumni._SAVE_REVIEW: _FakeResult(rows=[SimpleNamespace(batch_id="bat-abc123")]),
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(confirmed=profile.model_dump())]
            ),
        }
    )

    result = asyncio.run(save_review(engine, "bat-abc123", profile))  # type: ignore[arg-type]

    assert result.review_status == "reviewed"


# ── discard_batch: hard delete for a batch never mapped to an outcome ──


def test_discard_batch_deletes_a_never_stored_batch() -> None:
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[_batch_row(review_status="pending_review")]
            ),
            alumni._COUNT_BATCH_DOCUMENTS: _FakeResult(scalar=3),
            alumni._DISCARD_BATCH: _FakeResult(rows=[SimpleNamespace(batch_id="bat-abc123")]),
        }
    )

    result = asyncio.run(alumni.discard_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert result.batch_id == "bat-abc123"
    assert result.documents_deleted == 3
    discard_params = next(p for stmt, p in engine.log if stmt is alumni._DISCARD_BATCH)
    assert discard_params == {"batch_id": "bat-abc123"}
    assert engine.committed == [True]


def test_discard_batch_unknown_id_raises_without_deleting() -> None:
    engine = _FakeEngine({alumni._SELECT_BATCH_STATUS: _FakeResult(rows=[])})

    with pytest.raises(BatchNotFoundError):
        asyncio.run(alumni.discard_batch(engine, "bat-missing"))  # type: ignore[arg-type]

    assert engine.committed == []


def test_discard_batch_blocked_when_stored() -> None:
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[
                    _batch_row(
                        review_status="stored",
                        alumni_id="alm-existing",
                        stored_at=datetime(2026, 7, 18),
                    )
                ]
            ),
        }
    )

    with pytest.raises(AlreadyStoredError, match="alm-existing"):
        asyncio.run(alumni.discard_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert engine.committed == []  # nothing was touched


def test_discard_batch_blocked_when_reopened_after_being_stored() -> None:
    """review_status is back to 'pending_review' (a late add_documents call
    reopened it) but alumni_id is still set -- this batch WAS stored and
    must stay blocked, not just batches currently review_status='stored'."""
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[
                    _batch_row(
                        review_status="pending_review",
                        alumni_id="alm-existing",
                        stored_at=datetime(2026, 7, 18),
                    )
                ]
            ),
        }
    )

    with pytest.raises(AlreadyStoredError, match="alm-existing"):
        asyncio.run(alumni.discard_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert engine.committed == []


def test_discard_batch_blocked_when_alumni_id_null_but_ever_stored() -> None:
    """The real-world gap this guard was rewritten to close: a batch WAS
    stored, then its linked profile was hard-deleted (nulling alumni_id,
    per _UNLINK_ALUMNI_BATCHES) and later reopened by add_documents (resetting
    review_status to 'pending_review', per _REOPEN_BATCH_FOR_REVIEW) -- both
    alumni_id and review_status now look identical to a batch that was NEVER
    stored. stored_at alone survives both operations and must still block
    this from being discarded."""
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[
                    _batch_row(
                        review_status="pending_review",
                        alumni_id=None,
                        stored_at=datetime(2026, 7, 18),
                    )
                ]
            ),
        }
    )

    with pytest.raises(AlreadyStoredError, match="unknown"):
        asyncio.run(alumni.discard_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert engine.committed == []  # nothing was touched


class _RacingEngine:
    """_SELECT_BATCH_STATUS returns a not-yet-stored row on its first call and
    a now-stored row on its second -- simulating outcome() committing in the
    window between discard_batch()'s initial read and its delete."""

    def __init__(self) -> None:
        self.status_calls = 0
        self.log: list[tuple[Any, dict[str, Any] | None]] = []
        self.committed: list[bool] = []

    async def _execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        self.log.append((stmt, params))
        if stmt is alumni._SELECT_BATCH_STATUS:
            self.status_calls += 1
            if self.status_calls == 1:
                return _FakeResult(rows=[_batch_row(review_status="pending_review")])
            return _FakeResult(
                rows=[
                    _batch_row(
                        review_status="stored",
                        alumni_id="alm-won-the-race",
                        stored_at=datetime(2026, 7, 18),
                    )
                ]
            )
        if stmt is alumni._COUNT_BATCH_DOCUMENTS:
            return _FakeResult(scalar=1)
        if stmt is alumni._DISCARD_BATCH:
            return _FakeResult(rows=[])  # WHERE excluded the row: lost the race
        return _FakeResult()

    def _conn(self) -> Any:
        engine = self

        class _Conn:
            async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
                return await engine._execute(stmt, params)

        return _Conn()

    @asynccontextmanager
    async def connect(self) -> Any:
        yield self._conn()

    @asynccontextmanager
    async def begin(self) -> Any:
        try:
            yield self._conn()
        except BaseException:
            self.committed.append(False)
            raise
        self.committed.append(True)


def test_discard_batch_loses_the_outcome_race_raises_already_stored() -> None:
    """The initial read shows stored_at NULL, but outcome() commits and sets
    stored_at before the delete's WHERE clause evaluates -- the atomic
    'stored_at IS NULL' guard on _DISCARD_BATCH excludes the row (no
    RETURNING row), and a fresh read surfaces the real conflict instead of
    silently deleting a batch that just became a stored profile."""
    engine = _RacingEngine()

    with pytest.raises(AlreadyStoredError, match="alm-won-the-race"):
        asyncio.run(alumni.discard_batch(engine, "bat-abc123"))  # type: ignore[arg-type]


# ── purge_alumni_batch: permanent removal for the terminal state discard_batch() can never reach ──


def test_purge_alumni_batch_deletes_a_profile_less_stored_batch() -> None:
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[
                    _batch_row(
                        review_status="stored", alumni_id=None, stored_at=datetime(2026, 7, 18)
                    )
                ]
            ),
            alumni._COUNT_BATCH_DOCUMENTS: _FakeResult(scalar=2),
            alumni._PURGE_BATCH: _FakeResult(rows=[SimpleNamespace(batch_id="bat-abc123")]),
        }
    )

    result = asyncio.run(alumni.purge_alumni_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert result.batch_id == "bat-abc123"
    assert result.documents_deleted == 2
    purge_params = next(p for stmt, p in engine.log if stmt is alumni._PURGE_BATCH)
    assert purge_params == {"batch_id": "bat-abc123"}
    assert engine.committed == [True]


def test_purge_alumni_batch_unknown_id_raises_without_deleting() -> None:
    engine = _FakeEngine({alumni._SELECT_BATCH_STATUS: _FakeResult(rows=[])})

    with pytest.raises(BatchNotFoundError):
        asyncio.run(alumni.purge_alumni_batch(engine, "bat-missing"))  # type: ignore[arg-type]

    assert engine.committed == []


def test_purge_alumni_batch_blocked_while_profile_still_linked() -> None:
    engine = _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(
                rows=[
                    _batch_row(
                        review_status="stored",
                        alumni_id="alm-existing",
                        stored_at=datetime(2026, 7, 18),
                    )
                ]
            ),
        }
    )

    with pytest.raises(BatchStillLinkedError, match="alm-existing"):
        asyncio.run(alumni.purge_alumni_batch(engine, "bat-abc123"))  # type: ignore[arg-type]

    assert engine.committed == []  # nothing was touched


# ── outcome: story from the confirmed profile, storage split, amend-in-place ──


class _FakeAlumniPinecone:
    upserts: list[dict[str, Any]] = []
    embed_inputs: list[str] = []

    def __init__(self, api_key: str) -> None:
        self.inference = self

    def Index(self, name: str) -> "_FakeAlumniPinecone":  # noqa: N802 - SDK method name
        assert name == _SETTINGS.pinecone_alumni_index
        return self

    def upsert(self, vectors: list[dict[str, Any]]) -> None:
        _FakeAlumniPinecone.upserts.extend(vectors)


class _FakeAlumniEmbedder:
    """Fakes app.services.gemini_embed.get_embedder's return value -- the
    embed step moved off Pinecone's hosted inference (2026-10), so
    _FakeAlumniPinecone above no longer fakes embed() itself, only the
    Index/upsert side."""

    async def embed_batch(self, texts: list[str], *, task_type: str) -> list[list[float]]:
        _FakeAlumniPinecone.embed_inputs.extend(texts)
        return [[0.1, 0.2] for _ in texts]


def _outcome_engine(row: SimpleNamespace, university_name: str = "Test University") -> _FakeEngine:
    return _FakeEngine(
        {
            alumni._SELECT_BATCH_STATUS: _FakeResult(rows=[row]),
            alumni._SELECT_UNIVERSITY_NAME_FOR_OUTCOME: _FakeResult(
                rows=[SimpleNamespace(university_name=university_name)]
            ),
        }
    )


def _patch_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    """No LLM to fake anymore -- build_alumni_story_text() is a
    deterministic template, not a call (2026-08-16). Only the Pinecone
    embed/upsert side still needs faking."""
    _FakeAlumniPinecone.upserts = []
    _FakeAlumniPinecone.embed_inputs = []
    monkeypatch.setattr("app.services.alumni_story.Pinecone", _FakeAlumniPinecone)
    monkeypatch.setattr(
        "app.services.alumni_story.get_embedder", lambda settings: _FakeAlumniEmbedder()
    )


def test_outcome_story_comes_from_confirmed_profile_never_documents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_outcome(monkeypatch)
    engine = _outcome_engine(_batch_row(confirmed=CONFIRMED.model_dump()))

    stored = asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]

    expected = build_alumni_story_text(CONFIRMED, OUTCOME, "Test University")
    # the story is built ONLY from the confirmed profile + outcome...
    assert "Computer Science" in expected
    assert "MSc Data Science" in expected
    assert "3.6" in expected
    # ...and never from document text (redacted or otherwise) -- there is
    # no document-text input to this function at all, by construction
    assert stored.success_story == expected


def test_outcome_story_prompt_includes_nationality_when_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_outcome(monkeypatch)
    confirmed = CONFIRMED.model_copy(update={"alumni_nationality": "Bangladeshi"})
    engine = _outcome_engine(_batch_row(confirmed=confirmed.model_dump()))

    stored = asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]

    assert "Bangladeshi" in stored.success_story


def test_outcome_storage_split_vector_metadata_is_alumni_id_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_outcome(monkeypatch)
    engine = _outcome_engine(_batch_row(confirmed=CONFIRMED.model_dump()))

    stored = asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]

    expected_story = build_alumni_story_text(CONFIRMED, OUTCOME, "Test University")
    # full row to Postgres, fresh insert (no prior alumni_id on this batch)
    insert = next(p for stmt, p in engine.log if stmt is alumni._INSERT_ALUMNI)
    assert insert["alumni_cgpa"] == 3.6
    assert insert["alumni_grade_descriptor"] == "First Class"
    assert insert["raw_success_story_text"] == expected_story
    assert not any(stmt is alumni._UPDATE_ALUMNI for stmt, _ in engine.log)
    # only alumni_id + the story embedding to Pinecone — nothing else, ever
    [vector] = _FakeAlumniPinecone.upserts
    assert vector["id"] == stored.alumni_id
    assert vector["metadata"] == {"alumni_id": stored.alumni_id}
    assert _FakeAlumniPinecone.embed_inputs == [expected_story]
    assert stored.embedding_synced is True
    # the batch is marked stored in the same transaction as the insert
    marked = next(p for stmt, p in engine.log if stmt is alumni._MARK_BATCH_STORED)
    assert marked["alumni_id"] == stored.alumni_id
    synced = next(p for stmt, p in engine.log if stmt is alumni._MARK_ALUMNI_SYNCED)
    assert synced["alumni_id"] == stored.alumni_id


def test_outcome_blocks_an_entirely_empty_confirmed_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The required-field gate (see MissingRequiredFieldsError) is re-checked
    at outcome-mapping time too, not just in save_review -- defense against a
    batch reviewed before this gate existed, whose confirmed_profile is
    already persisted incomplete. Nothing about alumni_profiles.
    alumni_previous_major/alumni_cgpa's DB-level nullability changes here
    (that stays nullable, see migration 9d3e6a1c4f77) -- this blocks at the
    application layer before storage is ever attempted."""
    _patch_outcome(monkeypatch)
    empty_profile = ConfirmedProfile()
    engine = _outcome_engine(_batch_row(confirmed=empty_profile.model_dump()))

    with pytest.raises(MissingRequiredFieldsError) as exc_info:
        asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]

    assert exc_info.value.reasons == [
        "previous_major",
        "previous_degree_level",
        "cgpa_or_grade_descriptor",
        "nationality_or_residence_country",
    ]
    assert not any(stmt is alumni._INSERT_ALUMNI for stmt, _ in engine.log)  # nothing stored
    assert _FakeAlumniPinecone.upserts == []


def test_outcome_persists_previous_degree_level(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_outcome(monkeypatch)
    confirmed = CONFIRMED.model_copy(update={"alumni_previous_degree_level": "masters"})
    engine = _outcome_engine(_batch_row(confirmed=confirmed.model_dump()))

    asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]

    insert = next(p for stmt, p in engine.log if stmt is alumni._INSERT_ALUMNI)
    assert insert["alumni_previous_degree_level"] == "masters"


def test_outcome_persists_a_free_text_degree_level_not_in_the_original_three(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The field is free text, not a closed bachelors/masters/phd enum --
    confirm a real-world level like this round-trips into storage."""
    _patch_outcome(monkeypatch)
    confirmed = CONFIRMED.model_copy(
        update={"alumni_previous_degree_level": "Postgraduate Certificate"}
    )
    engine = _outcome_engine(_batch_row(confirmed=confirmed.model_dump()))

    asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]

    insert = next(p for stmt, p in engine.log if stmt is alumni._INSERT_ALUMNI)
    assert insert["alumni_previous_degree_level"] == "Postgraduate Certificate"


def test_outcome_amends_the_existing_alumni_profile_instead_of_duplicating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A document added after storage reopens the batch to 'reviewed'
    (add_documents' job) but keeps alumni_id -- outcome mapping must then
    UPDATE the existing row, not create a second one."""
    _patch_outcome(monkeypatch)
    engine = _outcome_engine(
        _batch_row(
            review_status="reviewed", confirmed=CONFIRMED.model_dump(), alumni_id="alm-existing"
        )
    )

    stored = asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]

    assert stored.alumni_id == "alm-existing"
    update = next(p for stmt, p in engine.log if stmt is alumni._UPDATE_ALUMNI)
    assert update["alumni_id"] == "alm-existing"
    assert not any(stmt is alumni._INSERT_ALUMNI for stmt, _ in engine.log)
    [vector] = _FakeAlumniPinecone.upserts
    assert vector["id"] == "alm-existing"  # same vector id, overwritten in place
    marked = next(p for stmt, p in engine.log if stmt is alumni._MARK_BATCH_STORED)
    assert marked["alumni_id"] == "alm-existing"


def test_outcome_upsert_failure_marks_the_row_orphaned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_outcome(monkeypatch)

    async def broken_upsert(settings: Settings, alumni_id: str, story: str) -> None:
        raise RuntimeError("pinecone down")

    monkeypatch.setattr("app.services.alumni.upsert_story_embedding", broken_upsert)
    engine = _outcome_engine(_batch_row(confirmed=CONFIRMED.model_dump()))

    stored = asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]

    assert stored.embedding_synced is False
    orphan = next(p for stmt, p in engine.log if stmt is alumni._MARK_ALUMNI_ORPHANED)
    assert orphan["alumni_id"] == stored.alumni_id
    assert not any(stmt is alumni._MARK_ALUMNI_SYNCED for stmt, _ in engine.log)


def test_outcome_refuses_a_story_with_pii(monkeypatch: pytest.MonkeyPatch) -> None:
    """enrolled_course/intake are raw admin-typed free text -- unlike every
    ConfirmedProfile field (already PII-scanned in save_review), these two
    are never independently scanned before reaching the story, so the
    defensive scan_pii() call on the final built text (map_outcome's own,
    not build_alumni_story_text's) is the only thing that can catch PII
    injected through them."""
    _patch_outcome(monkeypatch)
    leaky_outcome = OUTCOME.model_copy(
        update={"enrolled_course": "Contact the student at leaked.address@example.com for details"}
    )
    engine = _outcome_engine(_batch_row(confirmed=CONFIRMED.model_dump()))

    with pytest.raises(PiiInInputError, match="generated story"):
        asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", leaky_outcome))  # type: ignore[arg-type]

    assert not any(stmt is alumni._INSERT_ALUMNI for stmt, _ in engine.log)  # nothing stored
    assert _FakeAlumniPinecone.upserts == []


def test_outcome_requires_a_reviewed_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_outcome(monkeypatch)
    engine = _outcome_engine(_batch_row(review_status="pending_review", confirmed=None))

    with pytest.raises(NotReviewedError):
        asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]


def test_outcome_is_not_repeatable_without_a_new_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_outcome(monkeypatch)
    engine = _outcome_engine(
        _batch_row(
            review_status="stored", confirmed=CONFIRMED.model_dump(), alumni_id="alm-existing"
        )
    )

    with pytest.raises(AlreadyStoredError, match="alm-existing"):
        asyncio.run(map_outcome(engine, _SETTINGS, "bat-abc123", OUTCOME))  # type: ignore[arg-type]


# ── routes ──


def test_bulk_upload_route(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_bulk(
        engine: object,
        settings: object,
        files: list,
        password: object = None,
        uploaded_by: object = None,
    ) -> BulkUploadResult:
        captured["files"] = files
        return BulkUploadResult(
            batch_id="bat-abc123",
            documents=[
                BatchDocumentStatus(
                    upload_id="upl-abc123",
                    original_filename="resume.txt",
                    pii_redactions=5,
                    extraction_error=None,
                    extracted_profile={},
                    filename_key_mismatch=False,
                    created_at=datetime(2026, 7, 17),
                )
            ],
        )

    monkeypatch.setattr("app.services.alumni_intake.bulk_upload", fake_bulk)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bulk-upload",
            files=[
                ("files", ("resume.txt", RESUME_TXT, "text/plain")),
                ("files", ("sop.txt", b"my statement", "text/plain")),
            ],
        )

    assert response.status_code == 201
    assert response.json()["batch_id"] == "bat-abc123"
    assert response.json()["documents"][0]["upload_id"] == "upl-abc123"
    assert [name for name, _ in captured["files"]] == ["resume.txt", "sop.txt"]


def _fake_staged_batch(**overrides: Any) -> StagedBatch:
    defaults: dict[str, Any] = dict(
        batch_id="bat-abc123",
        documents=[],
        merged_profile={"alumni_cgpa": 3.6},
        field_sources={},
        merge_error=None,
        confirmed_profile=None,
        review_status="pending_review",
        alumni_id=None,
        existing_outcome=None,
        created_at=datetime(2026, 7, 17),
    )
    defaults.update(overrides)
    return StagedBatch(**defaults)


def test_pending_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_pending(engine: object) -> list[StagedBatch]:
        return [_fake_staged_batch()]

    monkeypatch.setattr("app.services.alumni.list_pending", fake_pending)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/alumni/pending")

    assert response.status_code == 200
    assert response.json()[0]["review_status"] == "pending_review"


def test_stored_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_stored(engine: object, limit: int = 20) -> list[StagedBatch]:
        return [_fake_staged_batch(review_status="stored", alumni_id="alm-xyz")]

    monkeypatch.setattr("app.services.alumni.list_stored", fake_stored)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/alumni/stored")

    assert response.status_code == 200
    assert response.json()[0]["alumni_id"] == "alm-xyz"


def test_stored_page_route_passes_filters_through(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    async def fake_page(engine: object, **kwargs: object) -> StoredBatchPage:
        seen.update(kwargs)
        return StoredBatchPage(
            items=[_fake_staged_batch(review_status="stored", alumni_id="alm-xyz")],
            total=9,
            page=int(kwargs["page"]),  # type: ignore[call-overload]
            page_size=int(kwargs["page_size"]),  # type: ignore[call-overload]
            counts=StoredTabCounts(stored=9, deleted=2, needs_retry=1),
        )

    monkeypatch.setattr("app.services.alumni.list_stored_page", fake_page)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get(
            "/alumni/stored/page",
            params={"page": 2, "tab": "deleted", "search": "uni", "uploaded_by_email": "a@b.co"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 9 and body["page"] == 2 and body["page_size"] == 4
    assert body["counts"] == {"stored": 9, "deleted": 2, "needs_retry": 1}
    assert body["items"][0]["alumni_id"] == "alm-xyz"
    assert seen["tab"] == "deleted" and seen["search"] == "uni"
    assert seen["uploaded_by_email"] == "a@b.co"


@pytest.mark.parametrize(
    "params",
    [{"page": 0}, {"page_size": 0}, {"page_size": 101}, {"tab": "bogus"}],
)
def test_stored_page_route_rejects_bad_params(params: dict[str, object]) -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.get("/alumni/stored/page", params=params).status_code == 422


def test_count_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_count(engine: object) -> int:
        return 7

    monkeypatch.setattr("app.services.alumni.count_profiles", fake_count)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/alumni/count")

    assert response.status_code == 200
    assert response.json() == {"total": 7}


def test_add_documents_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_add(
        engine: object, settings: object, batch_id: str, files: list, password: object = None
    ) -> StagedBatch:
        return _fake_staged_batch(batch_id=batch_id)

    monkeypatch.setattr("app.services.alumni_intake.add_documents", fake_add)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bat-abc123/documents",
            files=[("files", ("certificate.pdf", b"%PDF-", "application/pdf"))],
        )

    assert response.status_code == 201
    assert response.json()["batch_id"] == "bat-abc123"


def test_add_documents_route_not_found_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_add(
        engine: object, settings: object, batch_id: str, files: list, password: object = None
    ) -> StagedBatch:
        raise BatchNotFoundError(batch_id)

    monkeypatch.setattr("app.services.alumni_intake.add_documents", fake_add)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bat-missing/documents",
            files=[("files", ("certificate.pdf", b"%PDF-", "application/pdf"))],
        )

    assert response.status_code == 404


def _flush_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    flushed: list[str] = []

    async def fake_invalidate_all(redis: object) -> None:
        flushed.append("flushed")

    monkeypatch.setattr("app.api.routes.alumni.search_cache.invalidate_all", fake_invalidate_all)
    return flushed


def test_outcome_route_flushes_the_search_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    # a profile searched before this alumnus existed must not keep getting
    # the old no-precedent answer for the rest of the 24 h cache TTL
    async def fake_map_outcome(
        engine: object, settings: object, batch_id: str, outcome: object
    ) -> StoredAlumni:
        return StoredAlumni(
            alumni_id="alm-new",
            batch_id=batch_id,
            master_university_id="uni-x",
            enrolled_course="MSc",
            intake="Sep 2026",
            degree_level="MSc",
            success_story="story",
            embedding_synced=True,
        )

    monkeypatch.setattr("app.services.alumni.map_outcome", fake_map_outcome)
    flushed = _flush_spy(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bat-abc123/outcome",
            json={
                "master_university_id": "uni-x",
                "enrolled_course": "MSc",
                "intake": "Sep 2026",
                "degree_level": "MSc",
            },
        )

    assert response.status_code == 200
    assert flushed == ["flushed"]


def test_delete_alumni_route_flushes_the_search_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_delete(engine: object, settings: object, alumni_id: str) -> object:
        from app.services.admin_actions import DeleteAlumniProfileReport

        return DeleteAlumniProfileReport(alumni_id=alumni_id, success=True)

    monkeypatch.setattr("app.services.admin_actions.delete_alumni_profile", fake_delete)
    flushed = _flush_spy(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/alm-old")

    assert response.status_code == 200
    assert flushed == ["flushed"]


def test_remerge_batch_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_remerge(engine: object, settings: object, batch_id: str) -> StagedBatch:
        return _fake_staged_batch(batch_id=batch_id)

    monkeypatch.setattr("app.services.alumni_intake.remerge_batch", fake_remerge)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/alumni/bat-abc123/remerge")

    assert response.status_code == 200
    assert response.json()["batch_id"] == "bat-abc123"


def test_remerge_batch_route_not_found_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_remerge(engine: object, settings: object, batch_id: str) -> StagedBatch:
        raise BatchNotFoundError(batch_id)

    monkeypatch.setattr("app.services.alumni_intake.remerge_batch", fake_remerge)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/alumni/bat-missing/remerge")

    assert response.status_code == 404


def test_review_route_pii_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_review(engine: object, batch_id: str, profile: ConfirmedProfile) -> None:
        raise PiiInInputError("the confirmed profile", ["x@y.com"])

    monkeypatch.setattr("app.services.alumni.save_review", fake_review)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/alumni/bat-abc123/review", json=CONFIRMED.model_dump())

    assert response.status_code == 422
    assert "PII" in response.json()["detail"]


def test_outcome_route_returns_stored_record(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_outcome(
        engine: object, settings: object, batch_id: str, outcome: OutcomeRequest
    ) -> StoredAlumni:
        return StoredAlumni(
            alumni_id="alm-xyz",
            batch_id=batch_id,
            master_university_id=outcome.master_university_id,
            enrolled_course=outcome.enrolled_course,
            intake=outcome.intake,
            degree_level=outcome.degree_level,
            success_story="The student succeeded.",
            embedding_synced=True,
        )

    monkeypatch.setattr("app.services.alumni.map_outcome", fake_outcome)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/alumni/bat-abc123/outcome", json=OUTCOME.model_dump())

    assert response.status_code == 200
    body = response.json()
    assert body["alumni_id"] == "alm-xyz"
    assert body["embedding_synced"] is True


def test_outcome_route_conflict_when_not_reviewed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_outcome(*args: object) -> StoredAlumni:
        raise NotReviewedError("bat-abc123")

    monkeypatch.setattr("app.services.alumni.map_outcome", fake_outcome)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/alumni/bat-abc123/outcome", json=OUTCOME.model_dump())

    assert response.status_code == 409


# ── Delete Alumni Profile route — immediate hard delete, right-to-erasure ──


def test_delete_alumni_profile_route_returns_report(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.admin_actions import DeleteAlumniProfileReport

    async def fake_delete(engine: object, settings: object, alumni_id: str) -> Any:
        return DeleteAlumniProfileReport(alumni_id=alumni_id, batches_unlinked=1, success=True)

    monkeypatch.setattr("app.services.admin_actions.delete_alumni_profile", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/alm-xyz")

    assert response.status_code == 200
    body = response.json()
    assert body["alumni_id"] == "alm-xyz"
    assert body["batches_unlinked"] == 1
    assert body["success"] is True


def test_delete_alumni_profile_route_unknown_id_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.admin_actions import AlumniProfileNotFoundError

    async def fake_delete(engine: object, settings: object, alumni_id: str) -> Any:
        raise AlumniProfileNotFoundError(alumni_id)

    monkeypatch.setattr("app.services.admin_actions.delete_alumni_profile", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/alm-missing")

    assert response.status_code == 404


def test_delete_alumni_profile_route_pinecone_failure_returns_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.admin_actions import PineconeDeleteError

    async def fake_delete(engine: object, settings: object, alumni_id: str) -> Any:
        raise PineconeDeleteError("vector still present after every retry")

    monkeypatch.setattr("app.services.admin_actions.delete_alumni_profile", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/alm-xyz")

    assert response.status_code == 502


def test_delete_alumni_profile_route_not_configured_returns_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.admin_actions import AdminActionNotConfiguredError

    async def fake_delete(engine: object, settings: object, alumni_id: str) -> Any:
        raise AdminActionNotConfiguredError("PINECONE_API_KEY")

    monkeypatch.setattr("app.services.admin_actions.delete_alumni_profile", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/alm-xyz")

    assert response.status_code == 503


# ── Discard batch route — hard delete for a batch never mapped to an outcome ──


def test_discard_batch_route_returns_report(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.alumni import DiscardedBatch

    async def fake_discard(engine: object, batch_id: str) -> DiscardedBatch:
        return DiscardedBatch(batch_id=batch_id, documents_deleted=3)

    monkeypatch.setattr("app.services.alumni.discard_batch", fake_discard)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/batch/bat-abc123")

    assert response.status_code == 200
    body = response.json()
    assert body["batch_id"] == "bat-abc123"
    assert body["documents_deleted"] == 3


def test_discard_batch_route_unknown_id_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_discard(engine: object, batch_id: str) -> Any:
        raise BatchNotFoundError(batch_id)

    monkeypatch.setattr("app.services.alumni.discard_batch", fake_discard)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/batch/bat-missing")

    assert response.status_code == 404


def test_discard_batch_route_already_stored_returns_409(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_discard(engine: object, batch_id: str) -> Any:
        raise AlreadyStoredError(batch_id, "alm-existing")

    monkeypatch.setattr("app.services.alumni.discard_batch", fake_discard)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/batch/bat-abc123")

    assert response.status_code == 409
    assert "alm-existing" in response.json()["detail"]


# ── Purge batch route — permanent removal for the terminal state discard_batch() can never reach ──


def test_purge_batch_route_returns_report(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.alumni import PurgedBatch

    async def fake_purge(engine: object, batch_id: str) -> PurgedBatch:
        return PurgedBatch(batch_id=batch_id, documents_deleted=2)

    monkeypatch.setattr("app.services.alumni.purge_alumni_batch", fake_purge)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/batch/bat-abc123/purge")

    assert response.status_code == 200
    body = response.json()
    assert body["batch_id"] == "bat-abc123"
    assert body["documents_deleted"] == 2


def test_purge_batch_route_unknown_id_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_purge(engine: object, batch_id: str) -> Any:
        raise BatchNotFoundError(batch_id)

    monkeypatch.setattr("app.services.alumni.purge_alumni_batch", fake_purge)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/batch/bat-missing/purge")

    assert response.status_code == 404


def test_purge_batch_route_still_linked_returns_409(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_purge(engine: object, batch_id: str) -> Any:
        raise BatchStillLinkedError(batch_id, "alm-existing")

    monkeypatch.setattr("app.services.alumni.purge_alumni_batch", fake_purge)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/batch/bat-abc123/purge")

    assert response.status_code == 409
    assert "alm-existing" in response.json()["detail"]


# ── upload-in-progress tracking (app/services/upload_status.py) --
# visibility only, never changes bulk_upload/add_documents' own status codes
# or exceptions -- see each test's "unchanged" assertion.


def test_bulk_upload_route_tracks_attempt_id_status(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fake_bulk(
        engine: object,
        settings: object,
        files: list,
        password: object = None,
        uploaded_by: object = None,
    ) -> BulkUploadResult:
        return BulkUploadResult(batch_id="bat-abc123", documents=[])

    async def fake_set_processing(redis: object, attempt_id: str) -> None:
        calls.append(("processing", (attempt_id,)))

    async def fake_set_done(redis: object, attempt_id: str, batch_id: str) -> None:
        calls.append(("done", (attempt_id, batch_id)))

    monkeypatch.setattr("app.services.alumni_intake.bulk_upload", fake_bulk)
    monkeypatch.setattr("app.services.upload_status.set_processing", fake_set_processing)
    monkeypatch.setattr("app.services.upload_status.set_done", fake_set_done)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bulk-upload",
            data={"attempt_id": "try-1"},
            files=[("files", ("resume.txt", RESUME_TXT, "text/plain"))],
        )

    assert response.status_code == 201
    assert calls == [("processing", ("try-1",)), ("done", ("try-1", "bat-abc123"))]


def test_bulk_upload_route_without_attempt_id_skips_tracking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_bulk(
        engine: object,
        settings: object,
        files: list,
        password: object = None,
        uploaded_by: object = None,
    ) -> BulkUploadResult:
        return BulkUploadResult(batch_id="bat-abc123", documents=[])

    async def fail_if_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("must not touch upload_status when attempt_id is omitted")

    monkeypatch.setattr("app.services.alumni_intake.bulk_upload", fake_bulk)
    monkeypatch.setattr("app.services.upload_status.set_processing", fail_if_called)
    monkeypatch.setattr("app.services.upload_status.set_done", fail_if_called)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bulk-upload",
            files=[("files", ("resume.txt", RESUME_TXT, "text/plain"))],
        )

    assert response.status_code == 201


def test_bulk_upload_route_records_failure_and_still_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fake_bulk(
        engine: object,
        settings: object,
        files: list,
        password: object = None,
        uploaded_by: object = None,
    ) -> BulkUploadResult:
        raise RuntimeError("db connection lost")

    async def fake_set_processing(redis: object, attempt_id: str) -> None:
        calls.append(("processing", (attempt_id,)))

    async def fake_set_failed(redis: object, attempt_id: str, error: str) -> None:
        calls.append(("failed", (attempt_id, error)))

    monkeypatch.setattr("app.services.alumni_intake.bulk_upload", fake_bulk)
    monkeypatch.setattr("app.services.upload_status.set_processing", fake_set_processing)
    monkeypatch.setattr("app.services.upload_status.set_failed", fake_set_failed)

    with TestClient(app, raise_server_exceptions=False, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bulk-upload",
            data={"attempt_id": "try-1"},
            files=[("files", ("resume.txt", RESUME_TXT, "text/plain"))],
        )

    # unchanged behavior: an unexpected exception still surfaces as a 500
    assert response.status_code == 500
    assert calls == [("processing", ("try-1",)), ("failed", ("try-1", "db connection lost"))]


def test_add_documents_route_tracks_status_by_batch_id(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fake_add(
        engine: object, settings: object, batch_id: str, files: list, password: object = None
    ) -> StagedBatch:
        return _fake_staged_batch(batch_id=batch_id)

    async def fake_set_processing(redis: object, attempt_id: str) -> None:
        calls.append(("processing", (attempt_id,)))

    async def fake_set_done(redis: object, attempt_id: str, batch_id: str) -> None:
        calls.append(("done", (attempt_id, batch_id)))

    monkeypatch.setattr("app.services.alumni_intake.add_documents", fake_add)
    monkeypatch.setattr("app.services.upload_status.set_processing", fake_set_processing)
    monkeypatch.setattr("app.services.upload_status.set_done", fake_set_done)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bat-abc123/documents",
            files=[("files", ("certificate.pdf", b"%PDF-", "application/pdf"))],
        )

    assert response.status_code == 201
    assert calls == [("processing", ("bat-abc123",)), ("done", ("bat-abc123", "bat-abc123"))]


def test_add_documents_route_not_found_still_returns_404_and_records_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fake_add(
        engine: object, settings: object, batch_id: str, files: list, password: object = None
    ) -> StagedBatch:
        raise BatchNotFoundError(batch_id)

    async def fake_set_failed(redis: object, attempt_id: str, error: str) -> None:
        calls.append(("failed", (attempt_id, error)))

    monkeypatch.setattr("app.services.alumni_intake.add_documents", fake_add)
    monkeypatch.setattr("app.services.upload_status.set_failed", fake_set_failed)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bat-missing/documents",
            files=[("files", ("certificate.pdf", b"%PDF-", "application/pdf"))],
        )

    assert response.status_code == 404  # unchanged from before this feature
    assert calls == [("failed", ("bat-missing", str(BatchNotFoundError("bat-missing"))))]


# ── GET /alumni/upload-status/{attempt_id} ──


def test_upload_status_route_returns_processing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_status(redis: object, attempt_id: str) -> dict:
        return {"status": "processing"}

    monkeypatch.setattr("app.services.upload_status.get_status", fake_get_status)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/alumni/upload-status/try-1")

    assert response.status_code == 200
    assert response.json() == {"status": "processing", "batch_id": None, "error": None}


def test_upload_status_route_returns_done_with_batch_id(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_status(redis: object, attempt_id: str) -> dict:
        return {"status": "done", "batch_id": "bat-abc123"}

    monkeypatch.setattr("app.services.upload_status.get_status", fake_get_status)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/alumni/upload-status/try-1")

    assert response.status_code == 200
    assert response.json() == {"status": "done", "batch_id": "bat-abc123", "error": None}


def test_upload_status_route_returns_failed_with_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_status(redis: object, attempt_id: str) -> dict:
        return {"status": "failed", "error": "rate limited"}

    monkeypatch.setattr("app.services.upload_status.get_status", fake_get_status)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/alumni/upload-status/try-1")

    assert response.status_code == 200
    assert response.json() == {"status": "failed", "batch_id": None, "error": "rate limited"}


def test_upload_status_route_returns_unknown_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_status(redis: object, attempt_id: str) -> None:
        return None

    monkeypatch.setattr("app.services.upload_status.get_status", fake_get_status)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        # also proves /upload-status is registered before /{batch_id} -- a
        # swallowed route would 404 via get_batch's BatchNotFoundError instead
        response = client.get("/alumni/upload-status/try-nonexistent")

    assert response.status_code == 200
    assert response.json() == {"status": "unknown", "batch_id": None, "error": None}


# ── auth gating: every route on this router shares alumni.py's own
# require_shared_secret dependency, added in the pre-deploy security fix
# (was previously wide open -- see docs/roadmap.md). Mirrors
# test_student_submissions.py's own gate tests for the same dependency. ──


@pytest.mark.enforce_admin_auth
def test_delete_alumni_profile_returns_401_without_login() -> None:
    # 2026-08-03: moved off the shared secret entirely, onto the real
    # per-user RBAC system (app.core.admin_auth).
    with TestClient(app) as client:
        response = client.delete("/alumni/alm-x")
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_bulk_upload_returns_401_with_invalid_session() -> None:
    with TestClient(app, headers={"X-Admin-Session": "not-a-real-token"}) as client:
        response = client.post(
            "/alumni/bulk-upload",
            files=[("files", ("resume.txt", RESUME_TXT, "text/plain"))],
        )
    assert response.status_code == 401


def test_list_pending_succeeds_with_correct_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list_pending(engine: object) -> list:
        return []

    monkeypatch.setattr("app.services.alumni.list_pending", fake_list_pending)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/alumni/pending")

    assert response.status_code == 200  # not 401 -- proves the secret gate passed
    assert response.json() == []


# ── Activity logging (2026-10): every real alumni write action now calls
# activity.log_action, same pattern universities.py/course_entries.py/pdfs.py
# already use -- the Alumni page previously logged nothing at all to
# admin_action_log, so none of its actions ever showed up on /activity. ──


def _patch_log_action(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def fake_log_action(
        engine: object,
        user_id: str,
        action: str,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        detail: str | None = None,
    ) -> None:
        calls.append(
            {
                "user_id": user_id,
                "action": action,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "detail": detail,
            }
        )

    monkeypatch.setattr("app.api.routes.alumni.activity_service.log_action", fake_log_action)
    return calls


def test_bulk_upload_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_bulk(
        engine: object,
        settings: object,
        files: list,
        password: object = None,
        uploaded_by: object = None,
    ) -> BulkUploadResult:
        return BulkUploadResult(batch_id="bat-abc123", documents=[])

    monkeypatch.setattr("app.services.alumni_intake.bulk_upload", fake_bulk)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bulk-upload", files=[("files", ("resume.txt", RESUME_TXT, "text/plain"))]
        )

    assert response.status_code == 201
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_bulk_upload",
            "entity_type": "alumni_batch",
            "entity_id": "bat-abc123",
            "detail": "1 file(s)",
        }
    ]


def test_bulk_upload_zip_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_set_processing(redis: object, attempt_id: str) -> None:
        return None

    async def fake_stage_temp_zip(settings: object, zip_bytes: bytes) -> str:
        return "/tmp/fake.zip"

    def fake_apply_async(args: list[object]) -> SimpleNamespace:
        return SimpleNamespace(id="task-fake")

    monkeypatch.setattr("app.services.upload_status.set_processing", fake_set_processing)
    monkeypatch.setattr(
        "app.api.routes.alumni.alumni_intake_service.stage_temp_zip", fake_stage_temp_zip
    )
    monkeypatch.setattr(
        "app.api.routes.alumni.process_alumni_zip_upload.apply_async", fake_apply_async
    )
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bulk-upload-zip",
            files={"file": ("students.zip", b"fake zip bytes", "application/zip")},
            data={"attempt_id": "attempt-123"},
        )

    assert response.status_code == 202
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_bulk_upload_zip_queued",
            "entity_type": "alumni_batch",
            "entity_id": "attempt-123",
            "detail": "students.zip",
        }
    ]


def test_discard_batch_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.alumni import DiscardedBatch

    async def fake_discard(engine: object, batch_id: str) -> DiscardedBatch:
        return DiscardedBatch(batch_id=batch_id, documents_deleted=3)

    monkeypatch.setattr("app.services.alumni.discard_batch", fake_discard)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/batch/bat-abc123")

    assert response.status_code == 200
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_batch_discarded",
            "entity_type": "alumni_batch",
            "entity_id": "bat-abc123",
            "detail": "3 document(s) deleted",
        }
    ]


def test_purge_batch_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.alumni import PurgedBatch

    async def fake_purge(engine: object, batch_id: str) -> PurgedBatch:
        return PurgedBatch(batch_id=batch_id, documents_deleted=2)

    monkeypatch.setattr("app.services.alumni.purge_alumni_batch", fake_purge)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/batch/bat-abc123/purge")

    assert response.status_code == 200
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_batch_purged",
            "entity_type": "alumni_batch",
            "entity_id": "bat-abc123",
            "detail": "2 document(s) deleted",
        }
    ]


def test_add_documents_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_add(
        engine: object, settings: object, batch_id: str, files: list, password: object = None
    ) -> StagedBatch:
        return _fake_staged_batch(batch_id=batch_id)

    monkeypatch.setattr("app.services.alumni_intake.add_documents", fake_add)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/alumni/bat-abc123/documents",
            files=[("files", ("certificate.pdf", b"%PDF-", "application/pdf"))],
        )

    assert response.status_code == 201
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_documents_added",
            "entity_type": "alumni_batch",
            "entity_id": "bat-abc123",
            "detail": "1 file(s)",
        }
    ]


def test_remerge_batch_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_remerge(engine: object, settings: object, batch_id: str) -> StagedBatch:
        return _fake_staged_batch(batch_id=batch_id)

    monkeypatch.setattr("app.services.alumni_intake.remerge_batch", fake_remerge)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/alumni/bat-abc123/remerge")

    assert response.status_code == 200
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_batch_remerged",
            "entity_type": "alumni_batch",
            "entity_id": "bat-abc123",
            "detail": None,
        }
    ]


def test_review_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_review(engine: object, batch_id: str, profile: ConfirmedProfile) -> StagedBatch:
        return _fake_staged_batch(batch_id=batch_id)

    monkeypatch.setattr("app.services.alumni.save_review", fake_review)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/alumni/bat-abc123/review", json=CONFIRMED.model_dump())

    assert response.status_code == 200
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_batch_reviewed",
            "entity_type": "alumni_batch",
            "entity_id": "bat-abc123",
            "detail": None,
        }
    ]


def test_outcome_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_outcome(
        engine: object, settings: object, batch_id: str, outcome: OutcomeRequest
    ) -> StoredAlumni:
        return StoredAlumni(
            alumni_id="alm-xyz",
            batch_id=batch_id,
            master_university_id=outcome.master_university_id,
            enrolled_course=outcome.enrolled_course,
            intake=outcome.intake,
            degree_level=outcome.degree_level,
            success_story="The student succeeded.",
            embedding_synced=True,
        )

    monkeypatch.setattr("app.services.alumni.map_outcome", fake_outcome)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/alumni/bat-abc123/outcome", json=OUTCOME.model_dump())

    assert response.status_code == 200
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_outcome_stored",
            "entity_type": "alumni_profile",
            "entity_id": "alm-xyz",
            "detail": "MSc Data Science at uni-x",
        }
    ]


def test_delete_alumni_profile_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.admin_actions import DeleteAlumniProfileReport

    async def fake_delete(engine: object, settings: object, alumni_id: str) -> Any:
        return DeleteAlumniProfileReport(alumni_id=alumni_id, batches_unlinked=1, success=True)

    monkeypatch.setattr("app.services.admin_actions.delete_alumni_profile", fake_delete)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/alm-xyz")

    assert response.status_code == 200
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_profile_deleted",
            "entity_type": "alumni_profile",
            "entity_id": "alm-xyz",
            "detail": None,
        }
    ]


def test_retry_sync_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.retry_sync import AlumniRetrySyncReport

    async def fake_retry(engine: object, settings: object, alumni_id: str) -> AlumniRetrySyncReport:
        return AlumniRetrySyncReport(alumni_id=alumni_id, success=True)

    monkeypatch.setattr("app.services.retry_sync.retry_alumni_sync", fake_retry)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/alumni/alm-xyz/retry-sync")

    assert response.status_code == 200
    assert calls == [
        {
            "user_id": "usr-test-fixture01",
            "action": "alumni_retry_synced",
            "entity_type": "alumni_profile",
            "entity_id": "alm-xyz",
            "detail": None,
        }
    ]


def test_failed_alumni_action_does_not_log_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed action (404/409/422/etc.) must never log a success entry --
    log_action is only ever called after the real write already succeeded,
    same convention as every other resource's own logging call sites."""

    async def fake_discard(engine: object, batch_id: str) -> Any:
        raise BatchNotFoundError(batch_id)

    monkeypatch.setattr("app.services.alumni.discard_batch", fake_discard)
    calls = _patch_log_action(monkeypatch)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/alumni/batch/bat-missing")

    assert response.status_code == 404
    assert calls == []
