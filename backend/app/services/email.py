"""Resend + EmailJS dispatch for the widget's email-OTP unlock (Sprint 8/9.x)
and the admin panel's password-reset email (2026-08-06, app.services.
password_reset). Both go through the SAME email_dispatch._dispatch_email
provider-precedence chain (EmailJS -> Resend -> log) -- send_otp_email/
send_password_reset_email are just two different rendered subject/html/text
triples (email_render.py) handed to it, not two independent implementations
of the fallback logic.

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
    _render_otp_email_html,
    _render_otp_email_text,
    _render_password_reset_email_html,
    _render_password_reset_email_text,
)


async def send_otp_email(
    settings: Settings, to_email: str, code: str, expiry_minutes: int = 10
) -> None:
    """Never raises -- a delivery failure degrades to a logged warning, same
    reasoning as persist_ai_response's own "never let this take down the
    student-facing response" posture. The OTP code itself is still valid in
    Redis either way; a student who never receives the email can always hit
    the widget's own Resend-code button once delivery/configuration is
    fixed (unrelated "resend" -- see otp.py's resend_code, not this
    Resend-the-provider send). expiry_minutes defaults to 10 (matching
    otp.CODE_TTL_SECONDS) only for callers outside otp.py -- otp.py's own
    call site always passes the real value explicitly, see that module's
    own _send_code."""
    await _dispatch_email(
        settings,
        to_email,
        "Your ShabujGlobal verification code",
        _render_otp_email_html(code, expiry_minutes),
        _render_otp_email_text(code, expiry_minutes),
        dev_fallback_detail=f"OTP code for {to_email} is {code}",
        extra_emailjs_params={"code": code, "expiry_minutes": expiry_minutes},
    )


async def send_password_reset_email(
    settings: Settings, to_email: str, reset_url: str, expiry_minutes: int = 30
) -> None:
    """Never raises -- same "an email failure must never take down the real
    feature" posture as send_otp_email above. The reset token itself is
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
