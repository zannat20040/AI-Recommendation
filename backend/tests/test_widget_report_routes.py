"""POST /widget/submissions/{id}/request-report and
GET /widget/reports/{token} -- the email-gated full-report flow that
replaced the Sprint 8/9.x OTP-unlock routes (see the now-deleted
test_widget_otp_routes.py for that flow's own former tests). Public,
unauthenticated -- same trust boundary as submit-documents/review."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.student_submissions import SubmissionNotFoundError


def test_request_report_updates_the_contact_email_and_enqueues_the_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_update_contact_email(engine: object, submission_id: str, email: str) -> None:
        captured["submission_id"] = submission_id
        captured["email"] = email

    def fake_apply_async(args: list, **kwargs: object) -> None:
        captured["enqueued_submission_id"] = args[0]

    monkeypatch.setattr("app.api.routes.widget.update_contact_email", fake_update_contact_email)
    monkeypatch.setattr("app.api.routes.widget.send_match_report.apply_async", fake_apply_async)

    with TestClient(app) as client:
        response = client.post(
            "/widget/submissions/sub-x/request-report",
            json={"email": "student@example.com"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["queued"] is True
    assert captured["submission_id"] == "sub-x"
    assert captured["email"] == "student@example.com"
    assert captured["enqueued_submission_id"] == "sub-x"


def test_request_report_returns_404_for_an_unknown_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_update_contact_email(engine: object, submission_id: str, email: str) -> None:
        raise SubmissionNotFoundError(submission_id)

    monkeypatch.setattr("app.api.routes.widget.update_contact_email", fake_update_contact_email)

    with TestClient(app) as client:
        response = client.post(
            "/widget/submissions/sub-missing/request-report",
            json={"email": "student@example.com"},
        )

    assert response.status_code == 404


def test_request_report_rejects_an_invalid_email() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/widget/submissions/sub-x/request-report", json={"email": "not-an-email"}
        )
    assert response.status_code == 422


def test_get_report_returns_404_for_an_invalid_or_expired_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve_report_token(redis: object, token: str) -> None:
        return None

    monkeypatch.setattr("app.api.routes.widget.resolve_report_token", fake_resolve_report_token)

    with TestClient(app) as client:
        response = client.get("/widget/reports/not-a-real-token")

    assert response.status_code == 404


def test_get_report_returns_404_when_no_report_data_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve_report_token(redis: object, token: str) -> str:
        return "sub-x"

    async def fake_get_latest_ai_response(engine: object, submission_id: str) -> None:
        return None

    monkeypatch.setattr("app.api.routes.widget.resolve_report_token", fake_resolve_report_token)
    monkeypatch.setattr("app.api.routes.widget.get_latest_ai_response", fake_get_latest_ai_response)

    with TestClient(app) as client:
        response = client.get("/widget/reports/tok-abc123")

    assert response.status_code == 404


def test_get_report_returns_a_real_pdf_for_a_valid_token(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.matching import MatchResult

    async def fake_resolve_report_token(redis: object, token: str) -> str:
        return "sub-x"

    async def fake_get_latest_ai_response(engine: object, submission_id: str) -> MatchResult:
        return MatchResult(path="no_match", message="none found")

    def fake_render(result: MatchResult) -> bytes:
        return b"%PDF-fake-bytes"

    monkeypatch.setattr("app.api.routes.widget.resolve_report_token", fake_resolve_report_token)
    monkeypatch.setattr("app.api.routes.widget.get_latest_ai_response", fake_get_latest_ai_response)
    monkeypatch.setattr("app.api.routes.widget.render_match_report_pdf", fake_render)

    with TestClient(app) as client:
        response = client.get("/widget/reports/tok-abc123")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content == b"%PDF-fake-bytes"
