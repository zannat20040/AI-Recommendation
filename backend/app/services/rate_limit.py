"""Pre-deploy cost-protection fix: a reusable per-IP fixed-window rate
limiter for the widget's public, unauthenticated, paid-API-calling routes
(POST /matching/search, POST /widget/submit-documents). No rate-limiting of
any kind existed anywhere in this codebase before this module.

Key convention mirrors otp.py/search_cache.py: `ratelimit:{scope}:{client_ip}`
-> an integer counter, TTL = the window length. `INCR` on every request;
`EXPIRE` is set only on the FIRST increment in a window (count == 1), which
is what makes this a real fixed window rather than a sliding one that never
resets while requests keep arriving -- once the TTL lapses with no requests,
the key disappears and the next request starts a fresh window.

Fail-OPEN on a Redis error (allowed=True) -- deliberately the OPPOSITE of
otp.py's fail-closed posture. otp.py gates access to real PII (the actual
matched university/contact-unlock), where degrading to "open" would defeat
the point; this is a pure cost/abuse safety net layered on top of features
that must keep working for real students even if Redis is having a bad
moment -- the same "don't take down the real feature over an optional
protection" reasoning search_cache.py already uses for a down Redis.

Real numbers (not arbitrary, see each constant's own comment): reasoned from
realistic legitimate usage (one real student, a few retries, or several
concurrent real students behind one shared IP -- a university computer lab,
office, or cafe) vs. a script hammering an endpoint hundreds of times."""

from __future__ import annotations

import logging

from fastapi import HTTPException, Request, status
from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

# /matching/search calls Gemini for reasoning on EVERY request, uncached
# (search_cache.py caches only the pre-reasoning hard-filter/vector-search
# step) -- the single highest real-cost-per-flood endpoint in this codebase.
# 20/10min: generous enough that several real students behind one shared IP
# (a counselling office, a cafe) each submitting/retrying a few times never
# trips it, while still bounding a flooding script to at most 20 real Gemini
# calls per IP every 10 minutes instead of an unbounded number.
MATCHING_SEARCH_LIMIT = 20
MATCHING_SEARCH_WINDOW_SECONDS = 10 * 60

# /widget/submit-documents runs up to 3 sequential real Gemini calls per
# request (redact -> extract -> merge), real-measured at ~2m48s worst case,
# and accepts arbitrary file uploads -- more expensive per call than
# /matching/search, so a tighter budget. 5/10min still covers a real
# student's initial attempt plus a couple of genuine retries (a failed
# extraction, a dropped connection) without feeling restrictive.
SUBMIT_DOCUMENTS_LIMIT = 5
SUBMIT_DOCUMENTS_WINDOW_SECONDS = 10 * 60

# /widget/submit-profile makes no LLM call at all (classify_profile() is pure,
# in-memory logic) -- the real risk isn't AI cost, it's an unauthenticated
# endpoint that always writes a DB row, so an attacker could flood the
# database with junk submissions. Same shape as /matching/search (cap abuse
# VOLUME on a cheap-per-call route), not /submit-documents (cap expensive
# calls) -- reusing that already-considered number rather than inventing one.
SUBMIT_PROFILE_LIMIT = 20
SUBMIT_PROFILE_WINDOW_SECONDS = 10 * 60

# /widget/submissions/{id}/request-report doesn't gate viewing anything (no
# lock to brute-force) -- this just stops a submission_id from being used
# to spam one inbox with report emails. A generous per-hour cap, not a
# strict security boundary.
REQUEST_REPORT_LIMIT = 3
REQUEST_REPORT_WINDOW_SECONDS = 60 * 60

RATE_LIMIT_DETAIL = "Too many requests. Please wait a few minutes and try again."


def _rate_limit_key(scope: str, client_ip: str) -> str:
    return f"ratelimit:{scope}:{client_ip}"


def _client_ip(request: Request) -> str:
    # X-Real-IP first (2026-08-02, real spoofing risk confirmed against the
    # actual production nginx.conf): nginx's `proxy_set_header X-Real-IP
    # $remote_addr` REPLACES this header outright -- $remote_addr is the
    # real TCP peer nginx observed, not derived from any client-supplied
    # header, so a client sending its own X-Real-IP is simply overwritten
    # and never reaches this backend.
    #
    # X-Forwarded-For is NOT trustworthy the same way here: nginx builds it
    # via $proxy_add_x_forwarded_for, which APPENDS $remote_addr to whatever
    # the client already sent rather than replacing it. A request straight
    # to nginx carrying a forged "X-Forwarded-For: 6.6.6.6" arrives at this
    # backend as "6.6.6.6, <real ip>" -- taking the first (leftmost) entry
    # trusts the attacker-controlled value, defeating per-IP rate limiting
    # entirely (a fresh fake IP on every request). Kept only as a fallback
    # for a request with no reverse proxy in front at all (local dev).
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def _check_and_increment(redis: Redis, key: str, limit: int, window_seconds: int) -> bool:
    """Returns True if this request is allowed. Fail-open on any RedisError
    (see module docstring) -- a Redis outage must never take the widget
    down over a cost-protection safety net."""
    try:
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, window_seconds)
    except RedisError:
        logger.warning(
            "Rate limit check failed for %r (Redis unavailable?) -- failing open, request allowed",
            key,
            exc_info=True,
        )
        return True
    return count <= limit


def rate_limiter(scope: str, limit: int, window_seconds: int):
    """Returns a FastAPI dependency enforcing `limit` requests per client IP
    per `window_seconds` under the given `scope`. Use via
    `dependencies=[Depends(rate_limiter("my_scope", N, seconds))]` on a route
    decorator, the same pattern app.core.auth.require_shared_secret already
    uses elsewhere in this codebase."""

    async def _dependency(request: Request) -> None:
        clients = request.app.state.clients
        allowed = await _check_and_increment(
            clients.redis, _rate_limit_key(scope, _client_ip(request)), limit, window_seconds
        )
        if not allowed:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, RATE_LIMIT_DETAIL)

    return _dependency
