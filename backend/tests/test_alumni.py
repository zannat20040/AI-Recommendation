"""Alumni pipeline: two-pass extraction, review, outcome, storage split."""

import asyncio
import io
import json
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app
from app.services import alumni
from app.services.alumni import (
    AlreadyStoredError,
    BulkUploadItem,
    BulkUploadResult,
    ConfirmedProfile,
    GeneratedStory,
    NotReviewedError,
    OutcomeRequest,
    PiiInInputError,
    StagedUpload,
    StoredAlumni,
    bulk_upload,
    map_outcome,
    save_review,
)
from app.services.alumni_extraction import ExtractedAlumniProfile
from app.services.llm import LLMRateLimitError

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
    def __init__(self, rows: list[Any] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def all(self) -> list[Any]:
        return self._rows

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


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


class _FakeLLM:
    """Dispatches on the requested schema; records every prompt it is given."""

    model = "fake-model"

    def __init__(self, story: str = "The student, a Computer Science graduate, succeeded.") -> None:
        self.story = story
        self.calls: list[dict[str, Any]] = []
        self.extraction_raises: Exception | None = None

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema.__name__})
        if schema is ExtractedAlumniProfile:
            if self.extraction_raises is not None:
                raise self.extraction_raises
            return ExtractedAlumniProfile(
                alumni_previous_major="Computer Science",
                alumni_cgpa=3.6,
                alumni_ielts_score=6.5,
                alumni_work_experience_years=2,
                alumni_tuition_budget_paid=13000,
            )
        if schema is GeneratedStory:
            return GeneratedStory(story=self.story)
        raise AssertionError(f"unexpected schema {schema}")


def _patch_llm(monkeypatch: pytest.MonkeyPatch, llm: _FakeLLM) -> None:
    monkeypatch.setattr("app.services.alumni.get_structured_llm", lambda settings: llm)


CONFIRMED = ConfirmedProfile(
    alumni_previous_major="Computer Science",
    alumni_cgpa=3.6,
    alumni_ielts_score=6.5,
    alumni_work_experience_years=2,
    alumni_tuition_budget_paid=13000,
    alumni_visa_rejection_history=["Canada"],
)

OUTCOME = OutcomeRequest(
    master_university_id="uni-x",
    enrolled_course="MSc Data Science",
    intake="September 2026",
    degree_level="masters",
)


def _staging_row(
    review_status: str = "reviewed",
    confirmed: dict[str, Any] | None = None,
    alumni_id: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        upload_id="upl-abc123",
        original_filename="resume.txt",
        pii_redactions=5,
        extracted_profile={},
        extraction_error=None,
        confirmed_profile=json.dumps(confirmed) if confirmed else None,
        review_status=review_status,
        alumni_id=alumni_id,
        created_at=datetime(2026, 7, 17),
    )


# ── bulk upload: pass 1 before pass 2, redacted persistence ──


def test_bulk_upload_llm_never_sees_raw_pii(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _FakeLLM()
    _patch_llm(monkeypatch, llm)
    engine = _FakeEngine()

    result = asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    assert result.items[0].upload_id is not None
    assert result.items[0].pii_redactions >= 3
    # PASS 2's input is PASS 1's output: identifiers gone, placeholders present
    extraction_prompt = llm.calls[0]["user"]
    assert "selina.akter@example.com" not in extraction_prompt
    assert "selina" not in extraction_prompt.lower()
    assert "1712" not in extraction_prompt
    # the labeled Email:/Phone: lines were redacted, the header name replaced
    assert "Email: [REDACTED]" in extraction_prompt
    assert "[NAME]" in extraction_prompt
    # the profile facts still reach the LLM
    assert "3.60/4.00" in extraction_prompt
    assert "IELTS 6.5" in extraction_prompt


def test_bulk_upload_persists_only_redacted_text(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _FakeEngine()

    asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    insert_params = next(p for stmt, p in engine.log if stmt is alumni._INSERT_STAGING)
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
    engine = _FakeEngine()

    result = asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.txt", RESUME_TXT)]))  # type: ignore[arg-type]

    item = result.items[0]
    assert item.upload_id is not None  # review can proceed from a blank form
    assert item.extraction_error is not None and "429" in item.extraction_error
    insert_params = next(p for stmt, p in engine.log if stmt is alumni._INSERT_STAGING)
    assert insert_params["extraction_error"] == item.extraction_error


def test_bulk_upload_rejects_unsupported_files_without_aborting_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_llm(monkeypatch, _FakeLLM())
    engine = _FakeEngine()

    result = asyncio.run(
        bulk_upload(
            engine,  # type: ignore[arg-type]
            _SETTINGS,
            [("photo.jpg", b"binary"), ("resume.txt", RESUME_TXT)],
        )
    )

    assert result.items[0].upload_id is None
    assert ".pdf, .txt, and .docx" in (result.items[0].rejected_reason or "")
    assert result.items[1].upload_id is not None  # the good file still went through


def test_bulk_upload_docx_gets_the_same_pii_strip_as_txt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DOCX text funnels through extract_document_text into the identical
    redact_pii() pass used for PDF/TXT — same regex, same name detection."""
    llm = _FakeLLM()
    _patch_llm(monkeypatch, llm)
    engine = _FakeEngine()

    result = asyncio.run(bulk_upload(engine, _SETTINGS, [("resume.docx", RESUME_DOCX)]))  # type: ignore[arg-type]

    assert result.items[0].upload_id is not None
    assert result.items[0].pii_redactions >= 3
    extraction_prompt = llm.calls[0]["user"]
    assert "selina.akter@example.com" not in extraction_prompt
    assert "selina" not in extraction_prompt.lower()
    assert "1712" not in extraction_prompt
    assert "Email: [REDACTED]" in extraction_prompt
    assert "[NAME]" in extraction_prompt
    assert "3.60/4.00" in extraction_prompt
    assert "IELTS 6.5" in extraction_prompt


# ── review ──


def test_save_review_rejects_pii_in_text_fields() -> None:
    profile = CONFIRMED.model_copy(
        update={"alumni_previous_major": "CS (ask selina.akter@example.com)"}
    )
    engine = _FakeEngine()

    with pytest.raises(PiiInInputError, match="confirmed profile"):
        asyncio.run(save_review(engine, "upl-abc123", profile))  # type: ignore[arg-type]

    assert engine.log == []  # nothing was written


def test_save_review_stores_the_confirmed_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _FakeEngine(
        {
            alumni._SAVE_REVIEW: _FakeResult(rows=[SimpleNamespace(upload_id="upl-abc123")]),
            alumni._SELECT_STAGING_ONE: _FakeResult(
                rows=[_staging_row(confirmed=CONFIRMED.model_dump())]
            ),
        }
    )

    result = asyncio.run(save_review(engine, "upl-abc123", CONFIRMED))  # type: ignore[arg-type]

    saved = next(p for stmt, p in engine.log if stmt is alumni._SAVE_REVIEW)
    assert json.loads(saved["confirmed_profile"])["alumni_cgpa"] == 3.6
    assert result.review_status == "reviewed"


# ── outcome: story from the confirmed profile, storage split ──


class _FakeAlumniPinecone:
    upserts: list[dict[str, Any]] = []
    embed_inputs: list[str] = []

    def __init__(self, api_key: str) -> None:
        self.inference = self

    def embed(self, model: str, inputs: list[str], parameters: dict[str, Any]) -> list[Any]:
        _FakeAlumniPinecone.embed_inputs.extend(inputs)
        return [SimpleNamespace(values=[0.1, 0.2])]

    def Index(self, name: str) -> "_FakeAlumniPinecone":  # noqa: N802 - SDK method name
        assert name == _SETTINGS.pinecone_alumni_index
        return self

    def upsert(self, vectors: list[dict[str, Any]]) -> None:
        _FakeAlumniPinecone.upserts.extend(vectors)


def _outcome_engine(row: SimpleNamespace) -> _FakeEngine:
    return _FakeEngine({alumni._SELECT_STAGING_ONE: _FakeResult(rows=[row])})


def _patch_outcome(monkeypatch: pytest.MonkeyPatch, llm: _FakeLLM, exists: bool = True) -> None:
    _patch_llm(monkeypatch, llm)

    async def fake_exists(engine: object, university_id: str) -> bool:
        return exists

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    _FakeAlumniPinecone.upserts = []
    _FakeAlumniPinecone.embed_inputs = []
    monkeypatch.setattr("app.services.alumni.Pinecone", _FakeAlumniPinecone)


def test_outcome_story_comes_from_confirmed_profile_never_documents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _FakeLLM()
    _patch_outcome(monkeypatch, llm)
    engine = _outcome_engine(_staging_row(confirmed=CONFIRMED.model_dump()))

    stored = asyncio.run(map_outcome(engine, _SETTINGS, "upl-abc123", OUTCOME))  # type: ignore[arg-type]

    story_call = next(c for c in llm.calls if c["schema"] == "GeneratedStory")
    # the prompt is built ONLY from the confirmed profile + outcome...
    assert "Computer Science" in story_call["user"]
    assert "MSc Data Science" in story_call["user"]
    assert '"alumni_cgpa": 3.6' in story_call["user"]
    # ...and never from document text (redacted or otherwise)
    assert "Anonymized application documents" not in story_call["user"]
    assert "redacted_text" not in story_call["user"]
    assert stored.success_story == llm.story


def test_outcome_storage_split_vector_metadata_is_alumni_id_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _FakeLLM()
    _patch_outcome(monkeypatch, llm)
    engine = _outcome_engine(_staging_row(confirmed=CONFIRMED.model_dump()))

    stored = asyncio.run(map_outcome(engine, _SETTINGS, "upl-abc123", OUTCOME))  # type: ignore[arg-type]

    # full row to Postgres
    insert = next(p for stmt, p in engine.log if stmt is alumni._INSERT_ALUMNI)
    assert insert["alumni_cgpa"] == 3.6
    assert insert["raw_success_story_text"] == llm.story
    # only alumni_id + the story embedding to Pinecone — nothing else, ever
    [vector] = _FakeAlumniPinecone.upserts
    assert vector["id"] == stored.alumni_id
    assert vector["metadata"] == {"alumni_id": stored.alumni_id}
    assert _FakeAlumniPinecone.embed_inputs == [llm.story]
    assert stored.embedding_synced is True
    # the staging row is marked stored in the same transaction as the insert
    marked = next(p for stmt, p in engine.log if stmt is alumni._MARK_STAGING_STORED)
    assert marked["alumni_id"] == stored.alumni_id


def test_outcome_upsert_failure_marks_the_row_orphaned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _FakeLLM()
    _patch_outcome(monkeypatch, llm)

    def broken_upsert(settings: Settings, alumni_id: str, story: str) -> None:
        raise RuntimeError("pinecone down")

    monkeypatch.setattr("app.services.alumni._upsert_story_embedding_sync", broken_upsert)
    engine = _outcome_engine(_staging_row(confirmed=CONFIRMED.model_dump()))

    stored = asyncio.run(map_outcome(engine, _SETTINGS, "upl-abc123", OUTCOME))  # type: ignore[arg-type]

    assert stored.embedding_synced is False
    orphan = next(p for stmt, p in engine.log if stmt is alumni._MARK_ALUMNI_ORPHANED)
    assert orphan["alumni_id"] == stored.alumni_id


def test_outcome_refuses_a_story_with_pii(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _FakeLLM(story="Contact the student at leaked.address@example.com for details.")
    _patch_outcome(monkeypatch, llm)
    engine = _outcome_engine(_staging_row(confirmed=CONFIRMED.model_dump()))

    with pytest.raises(PiiInInputError, match="generated story"):
        asyncio.run(map_outcome(engine, _SETTINGS, "upl-abc123", OUTCOME))  # type: ignore[arg-type]

    assert not any(stmt is alumni._INSERT_ALUMNI for stmt, _ in engine.log)  # nothing stored
    assert _FakeAlumniPinecone.upserts == []


def test_outcome_requires_a_reviewed_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_outcome(monkeypatch, _FakeLLM())
    engine = _outcome_engine(_staging_row(review_status="pending_review", confirmed=None))

    with pytest.raises(NotReviewedError):
        asyncio.run(map_outcome(engine, _SETTINGS, "upl-abc123", OUTCOME))  # type: ignore[arg-type]


def test_outcome_is_not_repeatable(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_outcome(monkeypatch, _FakeLLM())
    engine = _outcome_engine(
        _staging_row(
            review_status="stored", confirmed=CONFIRMED.model_dump(), alumni_id="alm-existing"
        )
    )

    with pytest.raises(AlreadyStoredError, match="alm-existing"):
        asyncio.run(map_outcome(engine, _SETTINGS, "upl-abc123", OUTCOME))  # type: ignore[arg-type]


# ── routes ──


def test_bulk_upload_route(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_bulk(engine: object, settings: object, files: list) -> BulkUploadResult:
        captured["files"] = files
        return BulkUploadResult(
            items=[
                BulkUploadItem(
                    original_filename="resume.txt", upload_id="upl-abc123", pii_redactions=5
                )
            ]
        )

    monkeypatch.setattr("app.services.alumni.bulk_upload", fake_bulk)

    with TestClient(app) as client:
        response = client.post(
            "/alumni/bulk-upload",
            files=[
                ("files", ("resume.txt", RESUME_TXT, "text/plain")),
                ("files", ("sop.txt", b"my statement", "text/plain")),
            ],
        )

    assert response.status_code == 201
    assert response.json()["items"][0]["upload_id"] == "upl-abc123"
    assert [name for name, _ in captured["files"]] == ["resume.txt", "sop.txt"]


def test_pending_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_pending(engine: object) -> list[StagedUpload]:
        return [
            StagedUpload(
                upload_id="upl-abc123",
                original_filename="resume.txt",
                pii_redactions=5,
                extracted_profile={"alumni_cgpa": 3.6},
                extraction_error=None,
                review_status="pending_review",
                created_at=datetime(2026, 7, 17),
            )
        ]

    monkeypatch.setattr("app.services.alumni.list_pending", fake_pending)

    with TestClient(app) as client:
        response = client.get("/alumni/pending")

    assert response.status_code == 200
    assert response.json()[0]["review_status"] == "pending_review"


def test_review_route_pii_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_review(engine: object, upload_id: str, profile: ConfirmedProfile) -> None:
        raise PiiInInputError("the confirmed profile", ["x@y.com"])

    monkeypatch.setattr("app.services.alumni.save_review", fake_review)

    with TestClient(app) as client:
        response = client.post("/alumni/upl-abc123/review", json=CONFIRMED.model_dump())

    assert response.status_code == 422
    assert "PII" in response.json()["detail"]


def test_outcome_route_returns_stored_record(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_outcome(
        engine: object, settings: object, upload_id: str, outcome: OutcomeRequest
    ) -> StoredAlumni:
        return StoredAlumni(
            alumni_id="alm-xyz",
            upload_id=upload_id,
            master_university_id=outcome.master_university_id,
            enrolled_course=outcome.enrolled_course,
            intake=outcome.intake,
            degree_level=outcome.degree_level,
            success_story="The student succeeded.",
            embedding_synced=True,
        )

    monkeypatch.setattr("app.services.alumni.map_outcome", fake_outcome)

    with TestClient(app) as client:
        response = client.post("/alumni/upl-abc123/outcome", json=OUTCOME.model_dump())

    assert response.status_code == 200
    body = response.json()
    assert body["alumni_id"] == "alm-xyz"
    assert body["embedding_synced"] is True


def test_outcome_route_conflict_when_not_reviewed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_outcome(*args: object) -> StoredAlumni:
        raise NotReviewedError("upl-abc123")

    monkeypatch.setattr("app.services.alumni.map_outcome", fake_outcome)

    with TestClient(app) as client:
        response = client.post("/alumni/upl-abc123/outcome", json=OUTCOME.model_dump())

    assert response.status_code == 409
