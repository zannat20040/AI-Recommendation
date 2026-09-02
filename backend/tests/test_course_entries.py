"""Route tests for the course-PDF CRUD endpoints — services mocked."""

import asyncio
from datetime import datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.admin_auth import create_session, hash_password
from app.core.config import get_settings
from app.main import app
from app.services.course_entries import (
    CourseEntry,
    CourseEntryFields,
    CourseEntryNotFoundError,
    CoursePdfStatus,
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


def test_create_course_entry_accepts_programme_period(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_create(
        engine: object, university_id: str, fields: CourseEntryFields
    ) -> CourseEntry:
        captured["fields"] = fields
        return _entry()

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)

    payload = _fields_payload()
    payload["course_details"]["programme_period"] = "Postgraduate Programmes 2026-27"

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=payload)

    assert response.status_code == 201
    fields = captured["fields"]
    assert isinstance(fields, CourseEntryFields)
    assert fields.course_details.programme_period == "Postgraduate Programmes 2026-27"


def test_create_course_entry_defaults_programme_period_when_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real course entries created before this field existed send no
    programme_period at all -- must not 422, must default to ""."""
    captured: dict[str, object] = {}

    async def fake_create(
        engine: object, university_id: str, fields: CourseEntryFields
    ) -> CourseEntry:
        captured["fields"] = fields
        return _entry()

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)

    payload = _fields_payload()
    assert "programme_period" not in payload["course_details"]

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=payload)

    assert response.status_code == 201
    fields = captured["fields"]
    assert isinstance(fields, CourseEntryFields)
    assert fields.course_details.programme_period == ""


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


def test_create_course_entry_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: dict[str, object] = {}

    async def fake_create(
        engine: object, university_id: str, fields: CourseEntryFields
    ) -> CourseEntry:
        return _entry(university_id=university_id)

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["user_id"] = user_id
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=_fields_payload())

    assert response.status_code == 201
    assert logged["action"] == "course_entry_created"
    assert logged["entity_id"] == "uni-x"
    assert logged["detail"] == "MBA"  # _entry()'s course_name


def test_create_course_entry_failure_does_not_log_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logged = {"called": False}

    async def fake_create(*args: object) -> CourseEntry:
        raise UniversityNotFoundError("uni-missing")

    async def fake_log_action(*args: object, **kwargs: object) -> None:
        logged["called"] = True

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-missing/course-entries", json=_fields_payload())

    assert response.status_code == 404
    assert logged["called"] is False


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


def test_update_course_entry_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: dict[str, object] = {}

    async def fake_update(
        engine: object, university_id: str, entry_id: int, fields: CourseEntryFields
    ) -> CourseEntry:
        return _entry(entry_id, university_id)

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/1", json=_fields_payload())

    assert response.status_code == 200
    assert logged["action"] == "course_entry_updated"
    assert logged["entity_id"] == "uni-x"
    assert logged["detail"] == "MBA"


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

    async def fake_get(engine: object, university_id: str, entry_id: int) -> CourseEntry:
        return _entry(entry_id=entry_id, university_id=university_id)

    async def fake_delete(engine: object, university_id: str, entry_id: int) -> None:
        called["entry_id"] = entry_id

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)
    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/1")

    assert response.status_code == 204
    assert called["entry_id"] == 1


def test_delete_course_entry_logs_activity_with_course_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Delete doesn't return the deleted row, so the route must fetch the
    name BEFORE deleting -- confirms that fetch actually feeds the log."""
    logged: dict[str, object] = {}

    async def fake_get(engine: object, university_id: str, entry_id: int) -> CourseEntry:
        return _entry(entry_id=entry_id, university_id=university_id)

    async def fake_delete(engine: object, university_id: str, entry_id: int) -> None:
        pass

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)
    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/1")

    assert response.status_code == 204
    assert logged["action"] == "course_entry_deleted"
    assert logged["detail"] == "MBA"  # the fetched entry's course_name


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


# ── the university picker (GET /course-entries, no {university_id}) ──


def test_picker_lists_universities(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list(engine: object) -> list[dict]:
        return [
            {
                "master_university_id": "uni-a",
                "university_name": "A University",
                "course_pdf_completed": False,
                "course_pdf_downloaded": False,
                "course_entry_count": 0,
            },
            {
                "master_university_id": "uni-b",
                "university_name": "B University",
                "course_pdf_completed": True,
                "course_pdf_downloaded": True,
                "course_entry_count": 4,
            },
        ]

    monkeypatch.setattr("app.services.course_entries.list_universities_for_picker", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries")

    assert response.status_code == 200
    assert response.json() == [
        {
            "master_university_id": "uni-a",
            "university_name": "A University",
            "course_pdf_completed": False,
            "course_pdf_downloaded": False,
            "course_entry_count": 0,
        },
        {
            "master_university_id": "uni-b",
            "university_name": "B University",
            "course_pdf_completed": True,
            "course_pdf_downloaded": True,
            "course_entry_count": 4,
        },
    ]


# ── Completed/Downloaded tracking markers ──


def test_set_completed_returns_status(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_set_completed(engine: object, university_id: str, completed: bool) -> CoursePdfStatus:
        assert university_id == "uni-x"
        assert completed is True
        return CoursePdfStatus(completed=True, downloaded=False)

    monkeypatch.setattr("app.services.course_entries.set_completed", fake_set_completed)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch("/universities/uni-x/course-entries/completed", json={"completed": True})

    assert response.status_code == 200
    assert response.json() == {"completed": True, "downloaded": False}


def test_set_completed_unknown_university_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_set_completed(*args: object) -> CoursePdfStatus:
        raise UniversityNotFoundError("uni-missing")

    monkeypatch.setattr("app.services.course_entries.set_completed", fake_set_completed)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch(
            "/universities/uni-missing/course-entries/completed", json={"completed": True}
        )

    assert response.status_code == 404


def test_set_downloaded_returns_status(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_set_downloaded(engine: object, university_id: str, downloaded: bool) -> CoursePdfStatus:
        assert university_id == "uni-x"
        assert downloaded is True
        return CoursePdfStatus(completed=True, downloaded=True)

    monkeypatch.setattr("app.services.course_entries.set_downloaded", fake_set_downloaded)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch("/universities/uni-x/course-entries/downloaded", json={"downloaded": True})

    assert response.status_code == 200
    assert response.json() == {"completed": True, "downloaded": True}


def test_set_downloaded_unknown_university_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_set_downloaded(*args: object) -> CoursePdfStatus:
        raise UniversityNotFoundError("uni-missing")

    monkeypatch.setattr("app.services.course_entries.set_downloaded", fake_set_downloaded)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch(
            "/universities/uni-missing/course-entries/downloaded", json={"downloaded": True}
        )

    assert response.status_code == 404


@pytest.mark.enforce_admin_auth
def test_set_completed_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.patch("/universities/uni-x/course-entries/completed", json={"completed": True})
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_picker_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.get("/course-entries")
    assert response.status_code == 401


# ── real permission isolation: universities:read/write alone must NOT be
# enough to reach course_entries.py's routes anymore -- this is the whole
# point of splitting course_entries:read/write off as its own key. ──


def _create_restricted_role_session(role_id: str, grants: list[str]) -> tuple[str, str]:
    """Real role + real user + real session (create_session, same as
    test_files.py's own test_upload_rejects_a_role_without_files_write) --
    proves require_permission's actual DB lookup, not just a mocked
    dependency override."""
    email = f"{role_id}-{uuid4().hex[:8]}@example.com"

    async def setup() -> str:
        engine = create_async_engine(get_settings().database_url)
        redis = Redis.from_url(get_settings().redis_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("INSERT INTO admin_roles (role_id, display_name) VALUES (:r, :r)"),
                    {"r": role_id},
                )
                for grant in grants:
                    await conn.execute(
                        text(
                            "INSERT INTO admin_role_permissions (role_id, permission_key) "
                            "VALUES (:r, :g)"
                        ),
                        {"r": role_id, "g": grant},
                    )
                user_id = f"usr-{uuid4().hex[:12]}"
                await conn.execute(
                    text(
                        "INSERT INTO admin_users (user_id, email, password_hash, role_id) "
                        "VALUES (:uid, :email, :hash, :role)"
                    ),
                    {
                        "uid": user_id,
                        "email": email,
                        "hash": hash_password("a-real-password-123"),
                        "role": role_id,
                    },
                )
            return await create_session(redis, user_id)
        finally:
            await engine.dispose()
            await redis.aclose()

    return asyncio.run(setup()), email


def _cleanup_restricted_role(role_id: str, email: str) -> None:
    async def cleanup() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM admin_users WHERE email = :e"), {"e": email})
                await conn.execute(
                    text("DELETE FROM admin_role_permissions WHERE role_id = :r"), {"r": role_id}
                )
                await conn.execute(
                    text("DELETE FROM admin_roles WHERE role_id = :r"), {"r": role_id}
                )
        finally:
            await engine.dispose()

    asyncio.run(cleanup())


@pytest.mark.enforce_admin_auth
def test_universities_read_write_alone_cannot_reach_course_entries_routes() -> None:
    """The real isolation proof: a role with the OLD universities:read/
    write grants (what course_entries.py used before the split) but
    neither course_entries:read nor course_entries:write must now get a
    real 403 -- confirms the permission split actually took effect, not
    just that some permission is required."""
    role_id = f"unis-only-{uuid4().hex[:8]}"
    token, email = _create_restricted_role_session(
        role_id, ["universities:read", "universities:write"]
    )
    try:
        with TestClient(app) as client:
            list_response = client.get(
                "/universities/uni-x/course-entries", headers={"X-Admin-Session": token}
            )
            picker_response = client.get("/course-entries", headers={"X-Admin-Session": token})
        assert list_response.status_code == 403
        assert picker_response.status_code == 403
    finally:
        _cleanup_restricted_role(role_id, email)


@pytest.mark.enforce_admin_auth
def test_course_entries_read_grants_access_without_universities_read() -> None:
    """The other half of the same proof: course_entries:read ALONE (no
    universities:read/write at all) is sufficient -- a future narrow
    data-entry role genuinely doesn't need broader university access."""
    role_id = f"course-entries-only-{uuid4().hex[:8]}"
    token, email = _create_restricted_role_session(role_id, ["course_entries:read"])
    try:
        with TestClient(app) as client:
            response = client.get("/course-entries", headers={"X-Admin-Session": token})
        assert response.status_code == 200
    finally:
        _cleanup_restricted_role(role_id, email)
