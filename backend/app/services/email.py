"""Resend + EmailJS dispatch for the admin panel's password-reset email
(2026-08-06, app.services.password_reset) and the widget's email-gated
full-report link (2026-10, app.services.report_delivery -- replacing the
Sprint 8/9.x OTP-unlock email this module used to also send). All three
go through the SAME email_dispatch._dispatch_email provider-precedence
chain (EmailJS -> Resend -> log) -- each send_* function is just a
different rendered subject/html/text triple (email_render.py) handed to
it, not an independent implementation of the fallback logic. EmailJS uses
ONE shared dashboard template for all of them (settings.emailjs_template_id)
-- the actual content is driven entirely by the html_body/text_body params
passed through, not a per-email-type template.

Real state confirmed before this file existed (2026-08-01 investigation): no
email-provider integration anywhere in this codebase -- docs/roadmap.md lists
SendGrid as a still-unbuilt future sprint item, `pydantic[email]` is
unrelated (just EmailStr validation). This started as a SendGrid
integration; switched to Resend the same day (2026-08-01, real account +
API key provisioned) before any SendGrid account ever existed, so there is
no migration to reason about -- this is still the first real send path.

See email_dispatch.py for the EmailJS/Resend provider chain (endpoints,
fallback order, quota handling) and email_render.py for the HTML/text
templates.
"""

from __future__ import annotations

from app.core.config import Settings
from app.services.email_dispatch import _dispatch_email
from app.services.email_render import (
    _render_password_reset_email_html,
    _render_password_reset_email_text,
    _render_report_ready_email_html,
    _render_report_ready_email_text,
)


async def send_report_ready_email(settings: Settings, to_email: str, report_url: str) -> None:
    """Never raises -- same "an email failure must never take down the
    real feature" posture as send_password_reset_email below. The report
    itself is still generatable on demand (GET /widget/reports/{token}
    re-renders fresh every request) -- a student whose email never
    arrived can request a fresh one via request-report again. A plain
    link, not an attachment -- EmailJS's free tier (the only provider
    that currently delivers to real students) has no attachment support
    at all."""
    await _dispatch_email(
        settings,
        to_email,
        "Your full ShabujGlobal university report is ready",
        _render_report_ready_email_html(report_url),
        _render_report_ready_email_text(report_url),
        dev_fallback_detail=f"report link for {to_email} is {report_url}",
        extra_emailjs_params={"report_url": report_url},
    )


async def send_password_reset_email(
    settings: Settings, to_email: str, reset_url: str, expiry_minutes: int = 30
) -> None:
    """Never raises -- same "an email failure must never take down the real
    feature" posture as send_report_ready_email above. The reset token itself is
    still valid in Redis either way (app.services.password_reset); an admin
    whose reset email never arrived can just click the icon again to
    generate a fresh one. expiry_minutes defaults to 30, matching
    password_reset.RESET_TOKEN_TTL_SECONDS, only for callers that don't
    pass it explicitly -- the real call site always does."""
    await _dispatch_email(
        settings,
        to_email,
        "Reset your ShabujGlobal admin password",
        _render_password_reset_email_html(reset_url, expiry_minutes),
        _render_password_reset_email_text(reset_url, expiry_minutes),
        dev_fallback_detail=f"password reset link for {to_email} is {reset_url}",
        extra_emailjs_params={"reset_url": reset_url, "expiry_minutes": expiry_minutes},
    )
