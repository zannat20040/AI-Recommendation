"""EmailJS -> Resend -> log provider-precedence chain used by
send_report_ready_email and send_password_reset_email
(app/services/email.py) so the fallback logic can't drift between them.

EmailJS added 2026-08-06 as the real, WORKING send path: Resend's
onboarding@resend.dev test-mode sender (below) can only deliver to the
Resend account's own signup email, not real students, until
shabujglobal.com is domain-verified (still pending real DNS access).
EmailJS sends AS a real, already-owned Gmail/Outlook account (connected
once in the EmailJS dashboard, not in this codebase) instead of a
verified custom domain, so it can deliver to real student inboxes today.

Provider PRECEDENCE, not a double-send: exactly one provider's attempt
counts as "sent" per call. EmailJS is tried first (only if fully
configured -- all four of emailjs_service_id/template_id/public_key/
private_key set), falls back to Resend on either "not configured" or a
real EmailJS failure, and falls back further to logging the code/link
(existing dev/test posture) if Resend isn't configured either. Chaining to
Resend after an EmailJS failure costs nothing today (Resend can't deliver
to a real student either way, same test-mode limitation) and needs zero
code change to become useful the moment shabujglobal.com is verified --
same "config-only swap" reasoning this module already documents for
resend_from_email below.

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
triple-brace = unescaped-HTML convention) wrapping the whole rendered
email. Either way, the template's own "To Email" field must be set to
{{to_email}} in the EmailJS dashboard for the recipient to be dynamic per
send -- EmailJS templates default that field to the account's own test
address.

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

Blank api key degrades to logging the link/code instead of raising: same
"an optional integration being unconfigured must never take down the
real feature" posture as search_cache.py's Redis-down handling, and it's
also what makes these flows testable (Playwright included) without a
real account at all.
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
    module's own docstring) -- used by both send_report_ready_email and
    send_password_reset_email so the fallback logic can't drift between
    them. Never raises. `dev_fallback_detail` is whatever's safe and
    useful to log when neither provider is configured (a report link, or
    a reset link) -- same dev/test posture as before, just no longer hardcoded to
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
