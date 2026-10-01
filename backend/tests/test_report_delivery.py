"""app/services/report_delivery.py -- orchestrates the 4 real steps behind
the email-gated full report. Every step mocked at its own module/function
boundary (matching this codebase's established "mock at the service-
function boundary, not deep internals" style, e.g. test_otp.py's own
former pattern) -- this file proves the ORCHESTRATION (what gets called,
in what order, with what data, and that failures degrade rather than
raise), not any one step's own internal correctness (those have their
own dedicated test files: test_report_pdf.py, test_report_access.py,
test_email.py)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.services import report_delivery
from app.services.matching import MatchResult
from app.services.student_submissions import SubmissionNotFoundError


def _result() -> MatchResult:
    return MatchResult(path="university_fallback", opening_message="hi")


def test_send_match_report_happy_path_calls_every_step_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_get_latest_ai_response(engine: object, submission_id: str) -> MatchResult:
        captured["looked_up_submission"] = submission_id
        return _result()

    async def fake_get_contact_email(engine: object, submission_id: str) -> str:
        return "student@example.com"

    def fake_render(result: MatchResult) -> bytes:
        captured["rendered_result"] = result
        return b"%PDF-fake"

    async def fake_create_report_token(redis: object, submission_id: str) -> str:
        captured["token_for_submission"] = submission_id
        return "tok-abc123"

    async def fake_send_report_ready_email(
        settings: object, to_email: str, report_url: str
    ) -> None:
        captured["sent_to"] = to_email
        captured["report_url"] = report_url

    monkeypatch.setattr(report_delivery, "get_latest_ai_response", fake_get_latest_ai_response)
    monkeypatch.setattr(report_delivery, "get_contact_email", fake_get_contact_email)
    monkeypatch.setattr(report_delivery, "render_match_report_pdf", fake_render)
    monkeypatch.setattr(report_delivery, "create_report_token", fake_create_report_token)
    monkeypatch.setattr(report_delivery, "send_report_ready_email", fake_send_report_ready_email)

    settings = type("S", (), {"backend_base_url": "https://api.example.com"})()
    asyncio.run(
        report_delivery.send_match_report(
            engine=object(), redis=object(), settings=settings, submission_id="sub-x"
        )
    )

    assert captured["looked_up_submission"] == "sub-x"
    assert captured["token_for_submission"] == "sub-x"
    assert captured["sent_to"] == "student@example.com"
    assert captured["report_url"] == "https://api.example.com/widget/reports/tok-abc123"
    assert captured["rendered_result"].opening_message == "hi"


def test_send_match_report_does_nothing_when_no_ai_response_is_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get_latest_ai_response(engine: object, submission_id: str) -> None:
        return None

    def never_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("must not be reached when there's no stored result")

    monkeypatch.setattr(report_delivery, "get_latest_ai_response", fake_get_latest_ai_response)
    monkeypatch.setattr(report_delivery, "get_contact_email", never_called)
    monkeypatch.setattr(report_delivery, "render_match_report_pdf", never_called)

    settings = type("S", (), {"backend_base_url": "https://api.example.com"})()
    asyncio.run(  # must not raise
        report_delivery.send_match_report(
            engine=object(), redis=object(), settings=settings, submission_id="sub-missing"
        )
    )


def test_send_match_report_does_nothing_when_the_submission_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get_latest_ai_response(engine: object, submission_id: str) -> MatchResult:
        return _result()

    async def fake_get_contact_email(engine: object, submission_id: str) -> str:
        raise SubmissionNotFoundError(submission_id)

    def never_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("must not render/send once the submission is confirmed gone")

    monkeypatch.setattr(report_delivery, "get_latest_ai_response", fake_get_latest_ai_response)
    monkeypatch.setattr(report_delivery, "get_contact_email", fake_get_contact_email)
    monkeypatch.setattr(report_delivery, "render_match_report_pdf", never_called)

    settings = type("S", (), {"backend_base_url": "https://api.example.com"})()
    asyncio.run(  # must not raise
        report_delivery.send_match_report(
            engine=object(), redis=object(), settings=settings, submission_id="sub-gone"
        )
    )


def test_send_match_report_does_nothing_when_token_creation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get_latest_ai_response(engine: object, submission_id: str) -> MatchResult:
        return _result()

    async def fake_get_contact_email(engine: object, submission_id: str) -> str:
        return "student@example.com"

    def fake_render(result: MatchResult) -> bytes:
        return b"%PDF-fake"

    async def fake_create_report_token(redis: object, submission_id: str) -> None:
        return None  # Redis unavailable

    def never_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("must not send an email with no valid token/link")

    monkeypatch.setattr(report_delivery, "get_latest_ai_response", fake_get_latest_ai_response)
    monkeypatch.setattr(report_delivery, "get_contact_email", fake_get_contact_email)
    monkeypatch.setattr(report_delivery, "render_match_report_pdf", fake_render)
    monkeypatch.setattr(report_delivery, "create_report_token", fake_create_report_token)
    monkeypatch.setattr(report_delivery, "send_report_ready_email", never_called)

    settings = type("S", (), {"backend_base_url": "https://api.example.com"})()
    asyncio.run(  # must not raise
        report_delivery.send_match_report(
            engine=object(), redis=object(), settings=settings, submission_id="sub-notoken"
        )
    )


def test_send_match_report_never_raises_on_an_unexpected_pdf_rendering_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get_latest_ai_response(engine: object, submission_id: str) -> MatchResult:
        return _result()

    async def fake_get_contact_email(engine: object, submission_id: str) -> str:
        return "student@example.com"

    def raising_render(result: MatchResult) -> bytes:
        raise RuntimeError("xhtml2pdf blew up")

    monkeypatch.setattr(report_delivery, "get_latest_ai_response", fake_get_latest_ai_response)
    monkeypatch.setattr(report_delivery, "get_contact_email", fake_get_contact_email)
    monkeypatch.setattr(report_delivery, "render_match_report_pdf", raising_render)

    settings = type("S", (), {"backend_base_url": "https://api.example.com"})()
    asyncio.run(  # must degrade to a logged warning, never crash the Celery task
        report_delivery.send_match_report(
            engine=object(), redis=object(), settings=settings, submission_id="sub-pdf-fail"
        )
    )
