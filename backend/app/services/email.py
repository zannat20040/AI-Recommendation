"""SendGrid dispatch for the widget's email-OTP unlock (Sprint 8/9.x).

Real state confirmed before this file existed (2026-08-01 investigation): no
SendGrid integration anywhere in this codebase -- docs/roadmap.md lists it as
a still-unbuilt future sprint item, `pydantic[email]` is unrelated (just
EmailStr validation). This is the first real send path.

Plain HTTPS call to SendGrid's own v3 API via the httpx dependency this
project already has (link_discovery.py/scraping.py's own
`httpx.AsyncClient(timeout=...)` per-call pattern) -- not the `sendgrid` SDK
package, which would just be a second HTTP client wrapping the exact same
one POST this project doesn't need a library for.

Requires a real SendGrid account + a verified sender identity/domain (the
user's own action, not something this code can provision) before real
delivery works -- `sendgrid_api_key`/`sendgrid_from_email` are blank
defaults until that exists. Blank key degrades to logging the code instead
of raising: same "an optional integration being unconfigured must never take
down the real feature" posture as search_cache.py's Redis-down handling,
and it's also what makes the OTP flow testable (Playwright included) before
a real account exists.
"""

from __future__ import annotations

import logging

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)

SENDGRID_TIMEOUT_SECONDS = 10
_SENDGRID_URL = "https://api.sendgrid.com/v3/mail/send"


async def send_otp_email(settings: Settings, to_email: str, code: str) -> None:
    """Never raises -- a delivery failure degrades to a logged warning, same
    reasoning as persist_ai_response's own "never let this take down the
    student-facing response" posture. The OTP code itself is still valid in
    Redis either way; a student who never receives the email can always hit
    Resend once delivery/configuration is fixed."""
    if not settings.sendgrid_api_key:
        logger.warning(
            "SendGrid not configured (sendgrid_api_key is blank) -- OTP code for %s is %s "
            "(dev-only fallback, never logged like this once a real key is set)",
            to_email,
            code,
        )
        return
    body = {
        "personalizations": [{"to": [{"email": to_email}]}],
        "from": {"email": settings.sendgrid_from_email},
        "subject": "Your ShabujGlobal verification code",
        "content": [
            {
                "type": "text/plain",
                "value": (
                    f"Your verification code is {code}. It expires in 10 minutes. "
                    "If you didn't request this, you can ignore this email."
                ),
            }
        ],
    }
    try:
        async with httpx.AsyncClient(timeout=SENDGRID_TIMEOUT_SECONDS) as client:
            response = await client.post(
                _SENDGRID_URL,
                json=body,
                headers={"Authorization": f"Bearer {settings.sendgrid_api_key}"},
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("SendGrid send failed for %s (%s: %s)", to_email, type(exc).__name__, exc)
