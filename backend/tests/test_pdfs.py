"""Route tests for the PDF upload/remove/restore endpoints — services mocked."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.pdf_sources import (
    InvalidPdfError,
    PdfContentRead,
    PdfNotFoundError,
    PdfRemovedEntry,
    PdfSourceRead,
    PdfTooLargeError,
)
from app.services.universities import UniversityNotFoundError
from tests.conftest import ADMIN_AUTH_HEADERS

_PDF_BYTES = b"%PDF-1.4 fake content"


def _upload(client: TestClient, university_id: str = "uni-x") -> object:
    return client.post(
        f"/universities/{university_id}/pdfs",
        files={"file": ("prospectus.pdf", _PDF_BYTES, "application/pdf")},
    )


def test_upload_pdf_returns_201(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_save(
        engine: object, settings: object, university_id: str, filename: str, data: bytes
    ) -> PdfSourceRead:
        captured["university_id"] = university_id
        captured["filename"] = filename
        captured["data"] = data
        return PdfSourceRead(
            pdf_id="pdf-abc123",
            master_university_id=university_id,
            original_filename=filename,
            status="active",
            uploaded_at=datetime(2026, 7, 15),
        )

    monkeypatch.setattr("app.services.pdf_sources.save_pdf", fake_save)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = _upload(client)

    assert response.status_code == 201
    body = response.json()
    assert body["pdf_id"] == "pdf-abc123"
    assert "storage_path" not in body
    assert "extracted_text" not in body
    assert captured == {
        "university_id": "uni-x",
        "filename": "prospectus.pdf",
        "data": _PDF_BYTES,
    }


def test_upload_pdf_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: dict[str, object] = {}

    async def fake_save(
        engine: object, settings: object, university_id: str, filename: str, data: bytes
    ) -> PdfSourceRead:
        return PdfSourceRead(
            pdf_id="pdf-abc123",
            master_university_id=university_id,
            original_filename=filename,
            status="active",
            uploaded_at=datetime(2026, 7, 15),
        )

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.pdf_sources.save_pdf", fake_save)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = _upload(client)

    assert response.status_code == 201
    assert logged["action"] == "pdf_uploaded"
    assert logged["entity_id"] == "uni-x"
    assert logged["detail"] == "prospectus.pdf"


def test_upload_pdf_failure_does_not_log_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rejected upload (bad file, university not found, etc) must never
    show up in the activity log as if it succeeded."""
    logged = {"called": False}

    async def fake_save(*args: object) -> PdfSourceRead:
        raise InvalidPdfError("file does not start with %PDF-")

    async def fake_log_action(*args: object, **kwargs: object) -> None:
        logged["called"] = True

    monkeypatch.setattr("app.services.pdf_sources.save_pdf", fake_save)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = _upload(client)

    assert response.status_code == 422
    assert logged["called"] is False


def test_upload_pdf_unknown_university_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_save(*args: object) -> PdfSourceRead:
        raise UniversityNotFoundError("uni-missing")

    monkeypatch.setattr("app.services.pdf_sources.save_pdf", fake_save)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = _upload(client, "uni-missing")

    assert response.status_code == 404


def test_upload_pdf_invalid_file_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_save(*args: object) -> PdfSourceRead:
        raise InvalidPdfError("file does not start with %PDF-")

    monkeypatch.setattr("app.services.pdf_sources.save_pdf", fake_save)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = _upload(client)

    assert response.status_code == 422
    assert "%PDF-" in response.json()["detail"]


def test_upload_pdf_too_large_returns_413(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_save(*args: object) -> PdfSourceRead:
        raise PdfTooLargeError(999_999_999)

    monkeypatch.setattr("app.services.pdf_sources.save_pdf", fake_save)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = _upload(client)

    assert response.status_code == 413


def test_remove_pdf_flags_not_deletes(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_flag(
        engine: object, settings: object, redis: object, university_id: str, pdf_id: str
    ) -> PdfRemovedEntry:
        return PdfRemovedEntry(pdf_id=pdf_id, original_filename="prospectus.pdf", status="removed")

    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-abc123/remove")

    assert response.status_code == 200
    assert response.json()["status"] == "removed"


def test_remove_unknown_pdf_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_flag(
        engine: object, settings: object, redis: object, university_id: str, pdf_id: str
    ) -> PdfRemovedEntry:
        raise PdfNotFoundError(pdf_id)

    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-missing/remove")

    assert response.status_code == 404


def test_remove_pdf_cascade_failure_returns_502(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.whitelist import RemoveCascadeError

    async def fake_flag(
        engine: object, settings: object, redis: object, university_id: str, pdf_id: str
    ) -> PdfRemovedEntry:
        raise RemoveCascadeError("flagging live chunks in Pinecone failed; retrying Remove is safe")

    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-abc123/remove")

    assert response.status_code == 502


# ── auth gating: every route on this router shares the real per-user RBAC
# system (app.core.admin_auth), same as universities.py's own routes. ──


@pytest.mark.enforce_admin_auth
def test_remove_pdf_returns_401_without_login() -> None:
    # 2026-08-03: moved off the shared secret entirely, onto the real
    # per-user RBAC system (app.core.admin_auth).
    with TestClient(app) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-abc123/remove")
    assert response.status_code == 401


def test_pdf_content_returns_extracted_text(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_read(engine: object, university_id: str, pdf_id: str) -> PdfContentRead:
        assert (university_id, pdf_id) == ("uni-x", "pdf-abc")
        return PdfContentRead(
            pdf_id=pdf_id,
            original_filename="a.pdf",
            status="active",
            char_count=5,
            extracted_text="hello",
        )

    monkeypatch.setattr("app.services.pdf_sources.read_pdf_content", fake_read)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/pdfs/pdf-abc/content")
    assert response.status_code == 200
    assert response.json()["extracted_text"] == "hello"


def test_pdf_content_unknown_pdf_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_read(engine: object, university_id: str, pdf_id: str) -> PdfContentRead:
        raise PdfNotFoundError(pdf_id)

    monkeypatch.setattr("app.services.pdf_sources.read_pdf_content", fake_read)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/pdfs/pdf-nope/content")
    assert response.status_code == 404
