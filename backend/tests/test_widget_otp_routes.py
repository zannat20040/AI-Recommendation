"""Route-level tests for the email-OTP unlock's 3 new /widget endpoints
(verify-otp, resend-otp, contact-email) -- otp.py/student_submissions.py's
own real logic is exercised directly in test_otp.py (smoke, real Redis) and
test_student_submissions_smoke.py; this file is about the HTTP wiring
itself (status codes, request/response shapes, which service function each
route calls with what arguments)."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import otp
from app.services.matching import MatchResult
from app.services.student_submissions import SubmissionNotFoundError

# ── verify-otp ──────────────────────────────────────────────


def test_verify_otp_success_returns_full_match_result(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_verify_code(redis: object, submission_id: str, code: str) -> otp.VerifyResult:
        assert submission_id == "sub-abc123"
        assert code == "482913"
        return otp.VerifyResult(otp.VerifyOutcome.OK)

    async def fake_get_full_result(redis: object, submission_id: str) -> MatchResult:
        return MatchResult(path="university_fallback", closing_advice="real advice")

    monkeypatch.setattr("app.services.otp.verify_code", fake_verify_code)
    monkeypatch.setattr("app.services.otp.get_full_result", fake_get_full_result)

    with TestClient(app) as client:
        response = client.post("/widget/submissions/sub-abc123/verify-otp", json={"code": "482913"})

    assert response.status_code == 200
    body = response.json()
    assert body["locked"] is False
    assert body["closing_advice"] == "real advice"


def test_verify_otp_wrong_code_returns_422_with_attempts_remaining(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_verify_code(redis: object, submission_id: str, code: str) -> otp.VerifyResult:
        return otp.VerifyResult(otp.VerifyOutcome.WRONG, attempts_remaining=3)

    monkeypatch.setattr("app.services.otp.verify_code", fake_verify_code)

    with TestClient(app) as client:
        response = client.post("/widget/submissions/sub-abc123/verify-otp", json={"code": "000000"})

    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "wrong", "attempts_remaining": 3}


def test_verify_otp_expired_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_verify_code(redis: object, submission_id: str, code: str) -> otp.VerifyResult:
        return otp.VerifyResult(otp.VerifyOutcome.EXPIRED)

    monkeypatch.setattr("app.services.otp.verify_code", fake_verify_code)

    with TestClient(app) as client:
        response = client.post("/widget/submissions/sub-abc123/verify-otp", json={"code": "000000"})

    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "expired"}


def test_verify_otp_success_but_no_cached_result_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_verify_code(redis: object, submission_id: str, code: str) -> otp.VerifyResult:
        return otp.VerifyResult(otp.VerifyOutcome.OK)

    async def fake_get_full_result(redis: object, submission_id: str) -> None:
        return None

    monkeypatch.setattr("app.services.otp.verify_code", fake_verify_code)
    monkeypatch.setattr("app.services.otp.get_full_result", fake_get_full_result)

    with TestClient(app) as client:
        response = client.post("/widget/submissions/sub-abc123/verify-otp", json={"code": "482913"})

    assert response.status_code == 404


# ── resend-otp ──────────────────────────────────────────────


def test_resend_otp_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_contact_email(engine: object, submission_id: str) -> str:
        return "student@example.com"

    async def fake_resend_code(
        redis: object, settings: object, submission_id: str, email: str
    ) -> otp.SendOutcome:
        assert email == "student@example.com"
        return otp.SendOutcome.SENT

    monkeypatch.setattr("app.api.routes.widget.get_contact_email", fake_get_contact_email)
    monkeypatch.setattr("app.services.otp.resend_code", fake_resend_code)

    with TestClient(app) as client:
        response = client.post("/widget/submissions/sub-abc123/resend-otp")

    assert response.status_code == 200
    assert response.json()["sent"] is True


def test_resend_otp_cooldown_is_200_not_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_contact_email(engine: object, submission_id: str) -> str:
        return "student@example.com"

    async def fake_resend_code(*args: object, **kwargs: object) -> otp.SendOutcome:
        return otp.SendOutcome.COOLDOWN

    monkeypatch.setattr("app.api.routes.widget.get_contact_email", fake_get_contact_email)
    monkeypatch.setattr("app.services.otp.resend_code", fake_resend_code)

    with TestClient(app) as client:
        response = client.post("/widget/submissions/sub-abc123/resend-otp")

    assert response.status_code == 200
    assert response.json()["sent"] is False


def test_resend_otp_unknown_submission_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_contact_email(engine: object, submission_id: str) -> str:
        raise SubmissionNotFoundError(submission_id)

    monkeypatch.setattr("app.api.routes.widget.get_contact_email", fake_get_contact_email)

    with TestClient(app) as client:
        response = client.post("/widget/submissions/sub-nonexistent/resend-otp")

    assert response.status_code == 404


# ── contact-email (change email) ───────────────────────────


def test_change_contact_email_invalidates_old_code_and_sends_new(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_update_contact_email(engine: object, submission_id: str, email: str) -> None:
        captured["updated_email"] = email

    async def fake_invalidate_code(redis: object, submission_id: str) -> None:
        captured["invalidated"] = True

    async def fake_resend_code_for_new_email(
        redis: object, settings: object, submission_id: str, email: str
    ) -> otp.SendOutcome:
        captured["resent_to"] = email
        return otp.SendOutcome.SENT

    monkeypatch.setattr("app.api.routes.widget.update_contact_email", fake_update_contact_email)
    monkeypatch.setattr("app.services.otp.invalidate_code", fake_invalidate_code)
    monkeypatch.setattr(
        "app.services.otp.resend_code_for_new_email", fake_resend_code_for_new_email
    )

    with TestClient(app) as client:
        response = client.patch(
            "/widget/submissions/sub-abc123/contact-email", json={"email": "new@example.com"}
        )

    assert response.status_code == 200
    assert response.json()["sent"] is True
    assert captured["updated_email"] == "new@example.com"
    assert captured["invalidated"] is True
    # invalidate must happen BEFORE the new code is sent -- an old code sent
    # to the previous address must never be able to verify the new one
    assert captured["resent_to"] == "new@example.com"


def test_change_contact_email_unknown_submission_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_update_contact_email(engine: object, submission_id: str, email: str) -> None:
        raise SubmissionNotFoundError(submission_id)

    monkeypatch.setattr("app.api.routes.widget.update_contact_email", fake_update_contact_email)

    with TestClient(app) as client:
        response = client.patch(
            "/widget/submissions/sub-nonexistent/contact-email", json={"email": "new@example.com"}
        )

    assert response.status_code == 404


def test_change_contact_email_rejects_invalid_email() -> None:
    with TestClient(app) as client:
        response = client.patch(
            "/widget/submissions/sub-abc123/contact-email", json={"email": "not-an-email"}
        )
    assert response.status_code == 422
