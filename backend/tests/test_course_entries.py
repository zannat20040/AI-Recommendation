"""Route tests for the course-PDF CRUD endpoints — services mocked."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.course_entries import (
    CourseEntry,
    CourseEntryFields,
    CourseEntryNotFoundError,
)
from app.services.universities import UniversityNotFoundError
from tests.conftest import ADMIN_AUTH_HEADERS


def _fields_payload() -> dict:
    return {
        "course_details": {
            "course_name": "MBA",
            "degree_level": "MBA",
            "duration": "1 year full-time",
            "intakes": ["September 2026"],
            "study_mode": "Full-time",
            "campus": "Uxbridge Campus, London",
        },
        "entry_requirements": {
            "academic": "2:2",
            "english_test_type": "IELTS",
            "english_min_score": 6.5,
            "english_notes": None,
            "country_specific_requirements": None,
            "required_documents": ["Transcript"],
            "additional_requirements": None,
        },
        "fees": {"tuition_annual_gbp": 24500, "deposit_amount_gbp": 4000, "deposit_notes": None},
        "scholarships": [],
        "accommodation": {"university_accommodation": None, "private_accommodation": None},
        "important_dates": {
            "application_deadline": None,
            "scholarship_deadline": None,
            "deposit_deadline": None,
            "cas_deadline": None,
        },
        "enrolment": {
            "induction_date": None,
            "course_start_date": None,
            "latest_arrival_date": None,
        },
    }


def _entry(entry_id: int = 1, university_id: str = "uni-x") -> CourseEntry:
    return CourseEntry(
        id=entry_id,
        master_university_id=university_id,
        course_name="MBA",
        degree_level="MBA",
        fields=CourseEntryFields.model_validate(_fields_payload()),
        created_at=datetime(2026, 8, 20),
        updated_at=datetime(2026, 8, 20),
    )


def test_create_course_entry_returns_201(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_create(
        engine: object, university_id: str, fields: CourseEntryFields
    ) -> CourseEntry:
        captured["university_id"] = university_id
        captured["fields"] = fields
        return _entry()

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=_fields_payload())

    assert response.status_code == 201
    assert response.json()["course_name"] == "MBA"
    assert captured["university_id"] == "uni-x"


def test_create_course_entry_unknown_university_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_create(*args: object) -> CourseEntry:
        raise UniversityNotFoundError("uni-missing")

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-missing/course-entries", json=_fields_payload())

    assert response.status_code == 404


def test_create_course_entry_rejects_invalid_fields() -> None:
    payload = _fields_payload()
    payload["fees"]["tuition_annual_gbp"] = -100  # ge=0 violation, real Pydantic validation

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=payload)

    assert response.status_code == 422


def test_list_course_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list(engine: object, university_id: str) -> list[CourseEntry]:
        return [_entry(1), _entry(2)]

    monkeypatch.setattr("app.services.course_entries.list_course_entries", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/course-entries")

    assert response.status_code == 200
    assert len(response.json()) == 2


def test_update_course_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_update(
        engine: object, university_id: str, entry_id: int, fields: CourseEntryFields
    ) -> CourseEntry:
        assert entry_id == 1
        return _entry(1)

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/1", json=_fields_payload())

    assert response.status_code == 200


def test_update_unknown_course_entry_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_update(*args: object) -> CourseEntry:
        raise CourseEntryNotFoundError(99)

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/99", json=_fields_payload())

    assert response.status_code == 404


def test_delete_course_entry_is_a_real_hard_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    """No status column exists on this table at all -- delete really removes
    the row, confirmed design (no Pinecone/chunk involvement to flag)."""
    called = {}

    async def fake_delete(engine: object, university_id: str, entry_id: int) -> None:
        called["entry_id"] = entry_id

    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/1")

    assert response.status_code == 204
    assert called["entry_id"] == 1


def test_delete_unknown_course_entry_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_delete(*args: object) -> None:
        raise CourseEntryNotFoundError(99)

    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/99")

    assert response.status_code == 404


def test_download_course_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(engine: object, university_id: str, entry_id: int) -> CourseEntry:
        return _entry(entry_id)

    async def fake_name(engine: object, university_id: str) -> str:
        return "Brunel University London"

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)
    monkeypatch.setattr("app.services.course_entries.get_university_name", fake_name)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/course-entries/1/pdf")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
    assert "MBA September 2026.pdf" in response.headers["content-disposition"]


def test_download_course_pdf_unknown_entry_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(*args: object) -> CourseEntry:
        raise CourseEntryNotFoundError(99)

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/course-entries/99/pdf")

    assert response.status_code == 404


def test_download_courses_zip(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list(engine: object, university_id: str) -> list[CourseEntry]:
        return [_entry(1), _entry(2)]

    async def fake_name(engine: object, university_id: str) -> str:
        return "Brunel University London"

    monkeypatch.setattr("app.services.course_entries.list_course_entries", fake_list)
    monkeypatch.setattr("app.services.course_entries.get_university_name", fake_name)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/course-entries/zip")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "Brunel University London.zip" in response.headers["content-disposition"]
    assert response.content[:2] == b"PK"  # real zip magic bytes


def test_download_courses_zip_unknown_university_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_list(*args: object) -> list[CourseEntry]:
        raise UniversityNotFoundError("uni-missing")

    monkeypatch.setattr("app.services.course_entries.list_course_entries", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-missing/course-entries/zip")

    assert response.status_code == 404


# ── auth gating: shares universities.py's real per-user RBAC (app.core.admin_auth) ──


@pytest.mark.enforce_admin_auth
def test_list_course_entries_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.get("/universities/uni-x/course-entries")
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_delete_course_entry_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.delete("/universities/uni-x/course-entries/1")
    assert response.status_code == 401
