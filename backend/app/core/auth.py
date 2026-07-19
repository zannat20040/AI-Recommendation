"""Static shared-secret gate for the CRM/counsellor-facing routes (student
document-upload pipeline, Phase 1). Deliberately NOT a real auth system --
no per-partner keys, no sessions, no admin login. roadmap.md Sprint 10
still lists "confirm admin endpoints are auth-gated" as unbuilt; this is a
minimal stand-in scoped to exactly the new raw-document-bearing routes,
not a general auth framework, per explicit instruction (no separate admin
login, given the future embedded-widget plan).

CRITICAL: this secret must only ever be sent server-to-server. Any future
embedding widget that wants to call the CRM-facing routes MUST proxy the
request through its own backend -- never call these routes directly from
browser-side JS, which would expose the secret to anyone who opens
devtools.
"""

import secrets

from fastapi import Header, HTTPException, Request, status


async def require_shared_secret(
    request: Request, x_shared_secret: str | None = Header(default=None)
) -> None:
    settings = request.app.state.settings
    if not settings.crm_shared_secret:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "CRM_SHARED_SECRET is not configured"
        )
    if x_shared_secret is None or not secrets.compare_digest(
        x_shared_secret, settings.crm_shared_secret
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or missing shared secret")
