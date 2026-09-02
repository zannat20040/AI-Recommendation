"""Route tests for the Team Activity endpoints — service layer mocked.
Real cross-permission enforcement (activity:read required, heartbeat
needs only login) is proven against a real DB/session in
tests/test_activity_smoke.py, same split test_course_entries.py uses."""

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.activity import ActionLogEntry, DailySummary, LiveUser
from tests.conftest import ADMIN_AUTH_HEADERS


def test_heartbeat_returns_204_and_records(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_record(engine: object, redis: object, user_id: str, path: str) -> None:
        captured["user_id"] = user_id
        captured["path"] = path

    monkeypatch.setattr("app.services.activity.record_heartbeat", fake_record)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/admin/activity/heartbeat", json={"path": "/course-entries"})

    assert response.status_code == 204
    assert captured["path"] == "/course-entries"


def test_heartbeat_failure_is_swallowed_not_surfaced(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole point of the heartbeat route: a Redis/DB hiccup here must
    never show up as an error response to someone just using the app."""

    async def fake_record(*args: object) -> None:
        raise RuntimeError("redis is down")

    monkeypatch.setattr("app.services.activity.record_heartbeat", fake_record)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/admin/activity/heartbeat", json={"path": "/"})

    assert response.status_code == 204


def test_heartbeat_truncates_an_overlong_path(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_record(engine: object, redis: object, user_id: str, path: str) -> None:
        captured["path"] = path

    monkeypatch.setattr("app.services.activity.record_heartbeat", fake_record)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/admin/activity/heartbeat", json={"path": "/x" * 200})

    assert response.status_code == 204
    assert len(captured["path"]) == 255


def test_live_users(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_live(engine: object, redis: object) -> list[LiveUser]:
        return [
            LiveUser(
                user_id="usr-1",
                email="a@example.com",
                role_id="admin",
                path="/course-entries",
                active_since=datetime(2026, 9, 2, 10, 0, 0),
            )
        ]

    monkeypatch.setattr("app.services.activity.get_live_users", fake_live)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/admin/activity/live")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["email"] == "a@example.com"
    assert body[0]["path"] == "/course-entries"


def test_daily_summary_defaults_to_today(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_summary(engine: object, activity_date: date) -> list[DailySummary]:
        captured["activity_date"] = activity_date
        return []

    monkeypatch.setattr("app.services.activity.get_daily_summary", fake_summary)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/admin/activity/daily")

    assert response.status_code == 200
    assert captured["activity_date"] == date.today()


def test_daily_summary_accepts_explicit_date(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_summary(engine: object, activity_date: date) -> list[DailySummary]:
        captured["activity_date"] = activity_date
        return [
            DailySummary(
                user_id="usr-1",
                email="a@example.com",
                role_id="admin",
                active_seconds=125,
                action_counts={"course_entry_created": 3},
            )
        ]

    monkeypatch.setattr("app.services.activity.get_daily_summary", fake_summary)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/admin/activity/daily", params={"date": "2026-08-20"})

    assert response.status_code == 200
    assert captured["activity_date"] == date(2026, 8, 20)
    assert response.json()[0]["action_counts"] == {"course_entry_created": 3}


def test_user_action_log(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_log(engine: object, user_id: str, activity_date: date) -> list[ActionLogEntry]:
        captured["user_id"] = user_id
        captured["activity_date"] = activity_date
        return [
            ActionLogEntry(
                id=1,
                action="course_entry_created",
                entity_type="university",
                entity_id="uni-x",
                detail="MBA",
                created_at=datetime(2026, 8, 20, 9, 30),
            )
        ]

    monkeypatch.setattr("app.services.activity.get_action_log", fake_log)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get(
            "/admin/activity/daily/usr-1/log", params={"date": "2026-08-20"}
        )

    assert response.status_code == 200
    assert captured["user_id"] == "usr-1"
    assert response.json()[0]["detail"] == "MBA"


# ── auth gating ──


@pytest.mark.enforce_admin_auth
def test_heartbeat_requires_only_login_not_activity_read() -> None:
    """Reporting your OWN presence needs no special permission -- every
    logged-in admin may heartbeat, even one with zero other grants."""
    from tests.test_course_entries import _cleanup_restricted_role, _create_restricted_role_session
    from uuid import uuid4

    role_id = f"no-grants-{uuid4().hex[:8]}"
    token, email = _create_restricted_role_session(role_id, [])
    try:
        with TestClient(app) as client:
            response = client.post(
                "/admin/activity/heartbeat",
                json={"path": "/"},
                headers={"X-Admin-Session": token},
            )
        assert response.status_code == 204
    finally:
        _cleanup_restricted_role(role_id, email)


@pytest.mark.enforce_admin_auth
def test_live_users_requires_activity_read() -> None:
    from tests.test_course_entries import _cleanup_restricted_role, _create_restricted_role_session
    from uuid import uuid4

    role_id = f"no-activity-{uuid4().hex[:8]}"
    token, email = _create_restricted_role_session(role_id, ["universities:read"])
    try:
        with TestClient(app) as client:
            response = client.get(
                "/admin/activity/live", headers={"X-Admin-Session": token}
            )
        assert response.status_code == 403
    finally:
        _cleanup_restricted_role(role_id, email)


@pytest.mark.enforce_admin_auth
def test_live_users_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.get("/admin/activity/live")
    assert response.status_code == 401
