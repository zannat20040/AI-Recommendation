"""Route tests for the PDF upload + section review endpoints — services mocked."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.pdf_sections import (
    InvalidSectionIndexError,
    SectionCandidate,
    SectionNotFoundError,
    SectionRemovedEntry,
    SectionSelectionResult,
    SelectedSection,
)
from app.services.pdf_sources import (
    InvalidPdfError,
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
            storage_path="local://pdf-abc123.pdf",
            status="active",
            uploaded_at=datetime(2026, 7, 15),
        )

    monkeypatch.setattr("app.services.pdf_sources.save_pdf", fake_save)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = _upload(client)

    assert response.status_code == 201
    body = response.json()
    assert body["pdf_id"] == "pdf-abc123"
    assert body["storage_path"] == "local://pdf-abc123.pdf"
    assert captured == {
        "university_id": "uni-x",
        "filename": "prospectus.pdf",
        "data": _PDF_BYTES,
    }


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
    async def fake_flag(engine: object, university_id: str, pdf_id: str) -> PdfRemovedEntry:
        return PdfRemovedEntry(pdf_id=pdf_id, original_filename="prospectus.pdf", status="removed")

    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-abc123/remove")

    assert response.status_code == 200
    assert response.json()["status"] == "removed"


def test_remove_unknown_pdf_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_flag(engine: object, university_id: str, pdf_id: str) -> PdfRemovedEntry:
        raise PdfNotFoundError(pdf_id)

    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-missing/remove")

    assert response.status_code == 404


def test_list_sections_returns_tagged_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list(
        engine: object, settings: object, university_id: str, pdf_id: str
    ) -> list[SectionCandidate]:
        return [
            SectionCandidate(
                section_index=0,
                heading="TUITION FEES",
                content="15,000 GBP per year",
                char_count=19,
                suggested_data_type="tuition_fees",
                already_selected=False,
            ),
            SectionCandidate(
                section_index=1,
                heading="ACCOMMODATION",
                content="Halls cost 6,000 GBP",
                char_count=20,
                suggested_data_type="accommodation",
                already_selected=True,
            ),
        ]

    monkeypatch.setattr("app.services.pdf_sections.list_section_candidates", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/pdfs/pdf-abc123/sections")

    assert response.status_code == 200
    sections = response.json()["sections"]
    assert len(sections) == 2
    assert sections[0]["suggested_data_type"] == "tuition_fees"
    assert sections[1]["already_selected"] is True


def test_list_sections_unknown_pdf_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list(*args: object) -> list[SectionCandidate]:
        raise PdfNotFoundError("pdf-missing")

    monkeypatch.setattr("app.services.pdf_sections.list_section_candidates", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/pdfs/pdf-missing/sections")

    assert response.status_code == 404


def test_select_sections_returns_added_and_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_select(
        engine: object, settings: object, university_id: str, pdf_id: str, indexes: list[int]
    ) -> SectionSelectionResult:
        return SectionSelectionResult(
            added=[
                SelectedSection(
                    id=7, section_index=0, heading="TUITION FEES", data_type="tuition_fees"
                )
            ],
            skipped_existing=[1],
        )

    monkeypatch.setattr("app.services.pdf_sections.select_sections", fake_select)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/pdfs/pdf-abc123/sections", json={"section_indexes": [0, 1]}
        )

    assert response.status_code == 201
    body = response.json()
    assert body["added"] == [
        {"id": 7, "section_index": 0, "heading": "TUITION FEES", "data_type": "tuition_fees"}
    ]
    assert body["skipped_existing"] == [1]


def test_select_sections_rejects_empty_list() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/pdfs/pdf-abc123/sections", json={"section_indexes": []}
        )

    assert response.status_code == 422


def test_select_sections_out_of_range_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_select(*args: object) -> SectionSelectionResult:
        raise InvalidSectionIndexError([9], 3)

    monkeypatch.setattr("app.services.pdf_sections.select_sections", fake_select)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/pdfs/pdf-abc123/sections", json={"section_indexes": [9]}
        )

    assert response.status_code == 422
    assert "out of range" in response.json()["detail"]


def test_remove_section_flags_not_deletes(monkeypatch: pytest.MonkeyPatch) -> None:
    flagged: dict[str, object] = {}

    async def fake_flag(
        engine: object, university_id: str, pdf_id: str, section_id: int
    ) -> SectionRemovedEntry:
        flagged["args"] = (university_id, pdf_id, section_id)
        return SectionRemovedEntry(
            id=section_id, section_index=2, heading="ACCOMMODATION", status="removed"
        )

    monkeypatch.setattr("app.services.pdf_sections.flag_section_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-abc123/sections/5/remove")

    assert response.status_code == 200
    assert response.json()["status"] == "removed"
    assert flagged["args"] == ("uni-x", "pdf-abc123", 5)


def test_remove_unknown_section_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_flag(*args: object) -> SectionRemovedEntry:
        raise SectionNotFoundError(999)

    monkeypatch.setattr("app.services.pdf_sections.flag_section_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-abc123/sections/999/remove")

    assert response.status_code == 404


# ── auth gating: every route on this router shares pdfs.py's own
# require_shared_secret dependency, added in the pre-deploy security fix
# (was previously wide open -- see docs/roadmap.md). Mirrors
# test_student_submissions.py's own gate tests for the same dependency. ──


@pytest.mark.enforce_admin_auth
def test_remove_pdf_returns_401_without_login() -> None:
    # 2026-08-03: moved off the shared secret entirely, onto the real
    # per-user RBAC system (app.core.admin_auth).
    with TestClient(app) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-abc123/remove")
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_list_sections_returns_401_with_invalid_session() -> None:
    with TestClient(app, headers={"X-Admin-Session": "not-a-real-token"}) as client:
        response = client.get("/universities/uni-x/pdfs/pdf-abc123/sections")
    assert response.status_code == 401


def test_list_sections_succeeds_with_correct_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list_sections(
        engine: object, settings: object, university_id: str, pdf_id: str
    ) -> list:
        return []

    monkeypatch.setattr("app.services.pdf_sections.list_section_candidates", fake_list_sections)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/pdfs/pdf-abc123/sections")

    assert response.status_code == 200  # not 401 -- proves the secret gate passed
    assert response.json() == {"sections": []}
