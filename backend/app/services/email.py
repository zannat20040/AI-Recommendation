"""Resend + EmailJS dispatch for the widget's email-OTP unlock (Sprint 8/9.x)
and the admin panel's password-reset email (2026-08-06, app.services.
password_reset). Both go through the SAME _dispatch_email provider-
precedence chain (EmailJS -> Resend -> log) -- send_otp_email/
send_password_reset_email are just two different rendered subject/html/text
triples handed to it, not two independent implementations of the fallback
logic.

EmailJS added 2026-08-06 as the real, WORKING send path: Resend's
onboarding@resend.dev test-mode sender (below) can only deliver to the
Resend account's own signup email, not real students, until
shabujglobal.com is domain-verified (still pending real DNS access).
EmailJS sends AS a real, already-owned Gmail/Outlook account (connected
once in the EmailJS dashboard, not in this codebase) instead of a
verified custom domain, so it can deliver to real student inboxes today.

send_otp_email() tries EmailJS first (only if fully configured -- all
four of emailjs_service_id/template_id/public_key/private_key set), falls
back to Resend on either "not configured" or a real EmailJS failure, and
falls back further to logging the code (existing dev/test posture) if
Resend isn't configured either. This is provider PRECEDENCE, not a
double-send: exactly one provider's attempt counts as "sent" per call.
Chaining to Resend after an EmailJS failure costs nothing today (Resend
can't deliver to a real student either way, same test-mode limitation)
and needs zero code change to become useful the moment shabujglobal.com
is verified -- same "config-only swap" reasoning this file already
documents for resend_from_email below.

EmailJS's real REST API (https://www.emailjs.com/docs/rest-api/send/):
POST https://api.emailjs.com/api/v1.0/email/send, NOT the browser JS SDK
(@emailjs/browser) -- that SDK is a thin wrapper around this exact same
endpoint and would just be a second HTTP client for one POST, same
reasoning as the Resend call below. Two things make a SERVER-SIDE call to
this endpoint possible at all, confirmed via EmailJS's own docs + an
EmailJS maintainer's own words in github.com/orgs/emailjs-com/discussions
(2026-08-06 investigation, not assumed):
  1. "Allow EmailJS API for non-browser applications" must be switched on
     in the EmailJS dashboard under Account > Security -- OFF by default,
     rejects a plain server call otherwise.
  2. The request must include the account's PRIVATE key as `accessToken`
     (config.py's emailjs_private_key) alongside the public key (`user_id`)
     -- the public key alone authenticates a browser-origin call, not this.
Free tier: 200 requests/month per ACCOUNT (not per template/service), 2
templates max, 50KB request cap, no attachments (emailjs.com/pricing/).
Exceeding the monthly 200 returns HTTP 426 specifically (confirmed by
EmailJS maintainer xr0master, github.com/orgs/emailjs-com/discussions/70)
plus an alarm email to the account owner -- _send_via_emailjs below logs
that case by name instead of a generic failure, so a quota exhaustion
reads differently in the logs than a real outage/misconfiguration.

EmailJS renders its OWN dashboard-authored template, not raw HTML/text we
send -- template_params below ships the raw `code`/`expiry_minutes` AND
pre-rendered `html_body`/`text_body` (the exact same renderers Resend
uses) so the EmailJS template can be built either way: individual
{{code}}/{{expiry_minutes}} fields dropped into a template designed in
EmailJS's own editor, or a single {{{html_body}}} (EmailJS's own
triple-brace = unescaped-HTML convention) wrapping this file's whole
rendered email. Either way, the template's own "To Email" field must be
set to {{to_email}} in the EmailJS dashboard for the recipient to be
dynamic per send -- EmailJS templates default that field to the
account's own test address.


Real state confirmed before this file existed (2026-08-01 investigation): no
email-provider integration anywhere in this codebase -- docs/roadmap.md lists
SendGrid as a still-unbuilt future sprint item, `pydantic[email]` is
unrelated (just EmailStr validation). This started as a SendGrid
integration; switched to Resend the same day (2026-08-01, real account +
API key provisioned) before any SendGrid account ever existed, so there is
no migration to reason about -- this is still the first real send path.

Plain HTTPS call to Resend's own API (POST https://api.resend.com/emails)
via the httpx dependency this project already has (link_discovery.py/
scraping.py's own `httpx.AsyncClient(timeout=...)` per-call pattern) -- not
a provider SDK package, which would just be a second HTTP client wrapping
the exact same one POST this project doesn't need a library for.

`resend_from_email` is Resend's own shared test-mode sender
(onboarding@resend.dev), NOT a real @shabujglobal.com address -- domain
verification for shabujglobal.com is blocked on real DNS access, not
available yet (see config.py's own comment). Resend's test mode can only
DELIVER to the account's own signup email, not real students -- real
delivery to real student addresses doesn't work until the domain is
verified, tracked as a separate follow-up, not fixed here.

Blank api key degrades to logging the code instead of raising: same "an
optional integration being unconfigured must never take down the real
feature" posture as search_cache.py's Redis-down handling, and it's also
what makes the OTP flow testable (Playwright included) without a real
account at all.

HTML template (2026-08-02): fully inline-styled, table-based layout --
email clients (Gmail webmail strips <head>/<style> in many contexts,
Outlook desktop renders via Word's engine) don't reliably support external
CSS, so every rule lives on the element itself, same discipline as any
transactional-email template regardless of provider. Colors match the
widget/admin panel's real, CURRENT "Indigo Nightshift" tokens
(frontend/widget/src/tailwind.css's own --color-widget-primary/-brand --
NOT docs/design-tokens.md's emerald/brass palette, which that file's own
comment says this scheme already superseded on the admin panel). Outfit/
Plus Jakarta Sans (the widget's own fonts) are NOT loaded here -- web fonts
are unreliably supported in email HTML (most clients ignore @font-face/
<link>), so this uses a plain system-font stack instead of risking a
broken/inconsistent render; a system stack is the standard, safe choice for
transactional email, not a compromise specific to this project.
"""

from __future__ import annotations

import logging

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)

RESEND_TIMEOUT_SECONDS = 10
_RESEND_URL = "https://api.resend.com/emails"

EMAILJS_TIMEOUT_SECONDS = 10
_EMAILJS_URL = "https://api.emailjs.com/api/v1.0/email/send"
_EMAILJS_QUOTA_EXCEEDED_STATUS = 426

_FONT_STACK = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
_INDIGO = "#696cff"  # --color-widget-primary
_CYAN = "#00cfe8"  # --color-widget-brand
_INK = "#1c2321"  # near-black body text -- email needs LIGHT-background
# contrast, not the widget's own light-on-dark #e4e4f0 (see this file's own
# docstring: an email is read on a white canvas, not the widget's dark shell)
_INK_MUTED = "#6b7280"


def _render_otp_email_html(code: str, expiry_minutes: int) -> str:
    return f"""\
<!doctype html>
<html>
  <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:{_FONT_STACK};">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f7;padding:32px 16px;">
      <tr>
        <td align="center">
          <table role="presentation" width="480" cellpadding="0" cellspacing="0" style="max-width:480px;width:100%;background-color:#ffffff;border-radius:16px;border:1px solid #e5e7eb;overflow:hidden;">
            <tr>
              <td style="background-color:{_INDIGO};padding:22px 32px;">
                <span style="display:inline-block;width:9px;height:9px;border-radius:50%;background-color:{_CYAN};margin-right:9px;vertical-align:middle;"></span>
                <span style="font-size:17px;font-weight:800;color:#ffffff;letter-spacing:-0.2px;vertical-align:middle;">ShabujGlobal</span>
              </td>
            </tr>
            <tr>
              <td style="padding:36px 32px 8px 32px;">
                <p style="margin:0 0 4px 0;font-size:13px;font-weight:700;color:{_INK_MUTED};text-transform:uppercase;letter-spacing:0.6px;">
                  Verification code
                </p>
                <p style="margin:0;font-size:15px;line-height:1.55;color:{_INK};">
                  Enter this code to unlock your full university recommendation.
                </p>
              </td>
            </tr>
            <tr>
              <td style="padding:20px 32px;">
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#eef0ff;border:1px solid #d7d9ff;border-radius:12px;">
                  <tr>
                    <td align="center" style="padding:22px 16px;">
                      <span style="font-family:'Courier New',Courier,monospace;font-size:36px;font-weight:700;letter-spacing:10px;color:{_INDIGO};">
                        {code}
                      </span>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
            <tr>
              <td style="padding:0 32px 32px 32px;">
                <p style="margin:0 0 14px 0;font-size:13.5px;line-height:1.6;color:{_INK_MUTED};">
                  This code expires in {expiry_minutes} minutes.
                </p>
                <p style="margin:0;font-size:13.5px;line-height:1.6;color:{_INK_MUTED};">
                  If you didn't request this, you can safely ignore this email.
                </p>
              </td>
            </tr>
            <tr>
              <td style="padding:18px 32px;background-color:#fafafa;border-top:1px solid #eeeeee;">
                <p style="margin:0;font-size:12px;color:#9ca3af;">
                  ShabujGlobal &mdash; university recommendations, matched to your profile.
                </p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""


def _render_otp_email_text(code: str, expiry_minutes: int) -> str:
    # Plain-text MUST ship alongside the html field (Resend's own convention,
    # some clients/screen readers render this instead) -- kept as its own
    # function so the html/text pair can't drift out of sync silently.
    return (
        f"Your verification code is {code}. It expires in {expiry_minutes} minutes. "
        "If you didn't request this, you can ignore this email."
    )


_RESET_INDIGO_BUTTON_STYLE = (
    f"display:inline-block;background-color:{_INDIGO};color:#ffffff;"
    "font-size:14px;font-weight:700;text-decoration:none;padding:13px 28px;"
    "border-radius:9px;"
)


def _render_password_reset_email_html(reset_url: str, expiry_minutes: int) -> str:
    return f"""\
<!doctype html>
<html>
  <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:{_FONT_STACK};">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f7;padding:32px 16px;">
      <tr>
        <td align="center">
          <table role="presentation" width="480" cellpadding="0" cellspacing="0" style="max-width:480px;width:100%;background-color:#ffffff;border-radius:16px;border:1px solid #e5e7eb;overflow:hidden;">
            <tr>
              <td style="background-color:{_INDIGO};padding:22px 32px;">
                <span style="display:inline-block;width:9px;height:9px;border-radius:50%;background-color:{_CYAN};margin-right:9px;vertical-align:middle;"></span>
                <span style="font-size:17px;font-weight:800;color:#ffffff;letter-spacing:-0.2px;vertical-align:middle;">ShabujGlobal</span>
              </td>
            </tr>
            <tr>
              <td style="padding:36px 32px 8px 32px;">
                <p style="margin:0 0 4px 0;font-size:13px;font-weight:700;color:{_INK_MUTED};text-transform:uppercase;letter-spacing:0.6px;">
                  Password reset
                </p>
                <p style="margin:0;font-size:15px;line-height:1.55;color:{_INK};">
                  Someone requested a password reset for your ShabujGlobal admin account. Click below to choose a new password.
                </p>
              </td>
            </tr>
            <tr>
              <td align="center" style="padding:26px 32px;">
                <a href="{reset_url}" style="{_RESET_INDIGO_BUTTON_STYLE}">Reset password</a>
              </td>
            </tr>
            <tr>
              <td style="padding:0 32px 32px 32px;">
                <p style="margin:0 0 14px 0;font-size:13.5px;line-height:1.6;color:{_INK_MUTED};">
                  This link expires in {expiry_minutes} minutes and can only be used once.
                </p>
                <p style="margin:0;font-size:13.5px;line-height:1.6;color:{_INK_MUTED};">
                  If you didn't request this, you can safely ignore this email -- your password won't change unless you click the button above.
                </p>
              </td>
            </tr>
            <tr>
              <td style="padding:18px 32px;background-color:#fafafa;border-top:1px solid #eeeeee;">
                <p style="margin:0;font-size:12px;color:#9ca3af;">
                  ShabujGlobal &mdash; admin panel.
                </p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""


def _render_password_reset_email_text(reset_url: str, expiry_minutes: int) -> str:
    return (
        f"A password reset was requested for your ShabujGlobal admin account. "
        f"Open this link to choose a new password: {reset_url} . "
        f"It expires in {expiry_minutes} minutes and can only be used once. "
        "If you didn't request this, you can ignore this email."
    )


def _emailjs_configured(settings: Settings) -> bool:
    return bool(
        settings.emailjs_service_id
        and settings.emailjs_template_id
        and settings.emailjs_public_key
        and settings.emailjs_private_key
    )


async def _send_via_emailjs(
    settings: Settings,
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    extra_template_params: dict[str, object] | None = None,
) -> bool:
    """Real EmailJS REST API call (see this module's own docstring for the
    endpoint, the non-browser accessToken requirement, and why
    template_params ships both raw and pre-rendered fields). Returns True
    only on a confirmed 200 -- never raises, so a caller can fall back to
    Resend on False exactly like a blank api key falls back to logging."""
    body = {
        "service_id": settings.emailjs_service_id,
        "template_id": settings.emailjs_template_id,
        "user_id": settings.emailjs_public_key,
        "accessToken": settings.emailjs_private_key,
        "template_params": {
            # Both `email` and `to_email` sent (identical value) -- the real
            # dashboard template this was tested against (2026-08-06) turned
            # out to reference `email` for its "To Email" field, not
            # `to_email`; shipping both means this doesn't silently break
            # again if the template is ever rebuilt using the other name.
            # EmailJS ignores template_params keys a template doesn't
            # reference (confirmed during that same real test), so this
            # costs nothing.
            "email": to_email,
            "to_email": to_email,
            # Bound to the template's "From Name" field, confirmed via a real
            # send (2026-08-06) -- NOT a recipient display name, so this is
            # always the sender's own name, never the student's/admin's.
            "name": "ShabujGlobal",
            "subject": subject,
            "html_body": html_body,
            "text_body": text_body,
            **(extra_template_params or {}),
        },
    }
    try:
        async with httpx.AsyncClient(timeout=EMAILJS_TIMEOUT_SECONDS) as client:
            response = await client.post(_EMAILJS_URL, json=body)
            if response.status_code == _EMAILJS_QUOTA_EXCEEDED_STATUS:
                logger.warning(
                    "EmailJS free-tier monthly quota (200/month, account-wide) "
                    "exhausted -- falling back for %s. EmailJS also emails an "
                    "alarm notice to the account owner when this happens; "
                    "resets next billing cycle or on a plan upgrade.",
                    to_email,
                )
                return False
            response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("EmailJS send failed for %s (%s: %s)", to_email, type(exc).__name__, exc)
        return False
    return True


async def _send_via_resend(
    settings: Settings, to_email: str, subject: str, html_body: str, text_body: str
) -> None:
    """Never raises -- the caller (_dispatch_email) has no further fallback
    after this, so a failure here just logs, same posture as every other
    optional-integration failure in this codebase."""
    body = {
        "from": settings.resend_from_email,
        "to": [to_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }
    try:
        async with httpx.AsyncClient(timeout=RESEND_TIMEOUT_SECONDS) as client:
            response = await client.post(
                _RESEND_URL,
                json=body,
                headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Resend send failed for %s (%s: %s)", to_email, type(exc).__name__, exc)


async def _dispatch_email(
    settings: Settings,
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    *,
    dev_fallback_detail: str,
    extra_emailjs_params: dict[str, object] | None = None,
) -> None:
    """Shared EmailJS -> Resend -> log provider-precedence chain (see this
    module's own docstring) -- used by both send_otp_email and
    send_password_reset_email so the fallback logic can't drift between the
    two. Never raises. `dev_fallback_detail` is whatever's safe and useful
    to log when neither provider is configured (an OTP code, or a reset
    link) -- same dev/test posture as before, just no longer hardcoded to
    "the code"."""
    if _emailjs_configured(settings):
        if await _send_via_emailjs(
            settings, to_email, subject, html_body, text_body, extra_emailjs_params
        ):
            return
        # EmailJS is configured but this specific send failed (quota, outage,
        # bad config) -- fall through to Resend/log below rather than lose
        # the email entirely.
    if not settings.resend_api_key:
        logger.warning(
            "Neither EmailJS nor Resend is configured -- %s "
            "(dev-only fallback, never logged like this once a real provider is set)",
            dev_fallback_detail,
        )
        return
    await _send_via_resend(settings, to_email, subject, html_body, text_body)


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
