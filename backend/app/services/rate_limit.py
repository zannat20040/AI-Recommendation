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

RATE_LIMIT_DETAIL = "Too many requests. Please wait a few minutes and try again."


def _rate_limit_key(scope: str, client_ip: str) -> str:
    return f"ratelimit:{scope}:{client_ip}"


def _client_ip(request: Request) -> str:
    # Real deployments almost always sit behind a reverse proxy/load balancer
    # (nginx, Render, Railway, Cloudflare, ...) that sets this header to the
    # real originating client -- request.client.host alone would just be the
    # proxy's own address in that case. Falls back to request.client.host
    # for local/direct-connection dev. Trusting this header assumes the
    # proxy in front of this app sets/overwrites it (true of every common
    # setup) rather than passing through whatever an untrusted client sent --
    # worth confirming once the real production deployment target is picked.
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
