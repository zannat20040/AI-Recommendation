"""app.services.email -- EmailJS (real, working send path) + Resend
(fallback) + log-the-link (dev fallback) provider precedence for the
widget's email-gated full-report link. Real HTTP-layer mocking via
httpx.MockTransport (same technique as test_scraping.py's
_patch_firecrawl), not a stub that bypasses httpx entirely -- confirms
the real request shape/URL, not just that some function got called."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.services.email import send_password_reset_email, send_report_ready_email

# Every field explicit (never relying on Settings()'s bare defaults) --
# backend/.env has a REAL RESEND_API_KEY in this dev environment, which
# pydantic-settings' own env_file loading would otherwise leak into a
# "blank" fixture here, same reasoning test_config.py's _prod_settings
# already applies.
_EMAILJS_SETTINGS = Settings(
    emailjs_service_id="service-x",
    emailjs_template_id="template-x",
    emailjs_public_key="pub-x",
    emailjs_private_key="priv-x",
    resend_api_key="",
)
_RESEND_SETTINGS = Settings(
    emailjs_service_id="",
    emailjs_template_id="",
    emailjs_public_key="",
    emailjs_private_key="",
    resend_api_key="resend-key-x",
)
_BOTH_SETTINGS = Settings(
    emailjs_service_id="service-x",
    emailjs_template_id="template-x",
    emailjs_public_key="pub-x",
    emailjs_private_key="priv-x",
    resend_api_key="resend-key-x",
)
_NEITHER_SETTINGS = Settings(
    emailjs_service_id="",
    emailjs_template_id="",
    emailjs_public_key="",
    emailjs_private_key="",
    resend_api_key="",
)


def _patch_httpx(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[httpx.Request]:
    """Routes every httpx.AsyncClient call app.services.email_dispatch makes
    (both EmailJS and Resend use the same imported `httpx` module) through a
    real AsyncClient wired to a MockTransport -- `handler` decides the
    response per request, `requests` records every one actually made."""
    requests: list[httpx.Request] = []

    def recording_handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    real_client = httpx.AsyncClient

    def client_factory(**kwargs: Any) -> httpx.AsyncClient:
        return real_client(transport=httpx.MockTransport(recording_handler), **kwargs)

    monkeypatch.setattr("app.services.email_dispatch.httpx.AsyncClient", client_factory)
    return requests


def test_prefers_emailjs_when_fully_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _patch_httpx(monkeypatch, lambda req: httpx.Response(200, text="OK"))

    asyncio.run(
        send_report_ready_email(
            _BOTH_SETTINGS, "student@example.com", "https://x/widget/reports/tok123"
        )
    )

    assert len(requests) == 1  # EmailJS succeeded -- Resend never attempted
    req = requests[0]
    assert str(req.url) == "https://api.emailjs.com/api/v1.0/email/send"
    body = json.loads(req.content)
    assert body["service_id"] == "service-x"
    assert body["template_id"] == "template-x"
    assert body["user_id"] == "pub-x"
    assert body["accessToken"] == "priv-x"
    assert body["template_params"]["to_email"] == "student@example.com"
    assert body["template_params"]["report_url"] == "https://x/widget/reports/tok123"
    assert "tok123" in body["template_params"]["html_body"]


def test_falls_back_to_resend_on_emailjs_quota_exceeded(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "emailjs" in str(req.url):
            return httpx.Response(426, text="quota exceeded")
        return httpx.Response(200, json={"id": "resend-id"})

    requests = _patch_httpx(monkeypatch, handler)

    asyncio.run(
        send_report_ready_email(
            _BOTH_SETTINGS, "student@example.com", "https://x/widget/reports/tok456"
        )
    )

    assert len(requests) == 2
    assert "emailjs" in str(requests[0].url)
    assert "resend" in str(requests[1].url)


def test_falls_back_to_resend_on_a_real_emailjs_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "emailjs" in str(req.url):
            return httpx.Response(500, text="internal error")
        return httpx.Response(200, json={"id": "resend-id"})

    requests = _patch_httpx(monkeypatch, handler)

    asyncio.run(
        send_report_ready_email(
            _BOTH_SETTINGS, "student@example.com", "https://x/widget/reports/tok789"
        )
    )

    assert len(requests) == 2


def test_uses_resend_when_emailjs_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _patch_httpx(monkeypatch, lambda req: httpx.Response(200, json={"id": "resend-id"}))

    asyncio.run(
        send_report_ready_email(
            _RESEND_SETTINGS, "student@example.com", "https://x/widget/reports/tok222"
        )
    )

    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.resend.com/emails"


def test_logs_the_link_when_neither_provider_is_configured(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    requests = _patch_httpx(monkeypatch, lambda req: httpx.Response(200))

    with caplog.at_level(logging.WARNING):
        asyncio.run(
            send_report_ready_email(
                _NEITHER_SETTINGS, "student@example.com", "https://x/widget/reports/tok333"
            )
        )

    assert len(requests) == 0  # no real HTTP call attempted at all
    assert "tok333" in caplog.text


def test_emailjs_quota_exceeded_logs_by_name_not_a_generic_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _patch_httpx(monkeypatch, lambda req: httpx.Response(426))

    with caplog.at_level(logging.WARNING):
        asyncio.run(
            send_report_ready_email(
                _EMAILJS_SETTINGS, "student@example.com", "https://x/widget/reports/tok444"
            )
        )

    assert "quota" in caplog.text.lower()


# ── send_password_reset_email -- same dispatch chain, a link instead of a code ──


def test_password_reset_email_prefers_emailjs_when_fully_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _patch_httpx(monkeypatch, lambda req: httpx.Response(200, text="OK"))

    asyncio.run(
        send_password_reset_email(
            _BOTH_SETTINGS,
            "admin@example.com",
            "https://admin.example.com/reset-password?token=abc123",
            30,
        )
    )

    assert len(requests) == 1
    req = requests[0]
    assert str(req.url) == "https://api.emailjs.com/api/v1.0/email/send"
    body = json.loads(req.content)
    assert body["template_params"]["to_email"] == "admin@example.com"
    assert body["template_params"]["reset_url"] == (
        "https://admin.example.com/reset-password?token=abc123"
    )
    assert "abc123" in body["template_params"]["html_body"]
    assert "abc123" in body["template_params"]["text_body"]


def test_password_reset_email_falls_back_to_resend_on_emailjs_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "emailjs" in str(req.url):
            return httpx.Response(500)
        return httpx.Response(200, json={"id": "resend-id"})

    requests = _patch_httpx(monkeypatch, handler)

    asyncio.run(
        send_password_reset_email(
            _BOTH_SETTINGS, "admin@example.com", "https://x/reset-password?token=t", 30
        )
    )

    assert len(requests) == 2
    assert "emailjs" in str(requests[0].url)
    assert "resend" in str(requests[1].url)


def test_password_reset_email_logs_the_link_when_neither_provider_is_configured(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    requests = _patch_httpx(monkeypatch, lambda req: httpx.Response(200))

    with caplog.at_level(logging.WARNING):
        asyncio.run(
            send_password_reset_email(
                _NEITHER_SETTINGS,
                "admin@example.com",
                "https://x/reset-password?token=secret-tok",
                30,
            )
        )

    assert len(requests) == 0
    assert "secret-tok" in caplog.text
