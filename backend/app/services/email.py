"""Resend dispatch for the widget's email-OTP unlock (Sprint 8/9.x).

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
    if not settings.resend_api_key:
        logger.warning(
            "Resend not configured (resend_api_key is blank) -- OTP code for %s is %s "
            "(dev-only fallback, never logged like this once a real key is set)",
            to_email,
            code,
        )
        return
    body = {
        "from": settings.resend_from_email,
        "to": [to_email],
        "subject": "Your ShabujGlobal verification code",
        "html": _render_otp_email_html(code, expiry_minutes),
        "text": _render_otp_email_text(code, expiry_minutes),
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
