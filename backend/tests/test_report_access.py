"""app/services/report_access.py -- the full-report download token's
real Redis-backed store. Real Redis throughout (same convention as
test_password_reset.py, the module this one directly copies), marked
smoke. The one real behavioral difference from password_reset.py tested
here specifically: a report token survives being resolved more than
once (GET, not GETDEL) -- a report link is expected to be re-opened."""

import asyncio
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.core.config import get_settings
from app.services import report_access

pytestmark = pytest.mark.smoke


async def _redis() -> Redis:
    return Redis.from_url(get_settings().redis_url)


async def _scenario_create_and_resolve_multiple_times() -> None:
    redis = await _redis()
    submission_id = f"sub-reportaccess-smoke-{uuid4().hex[:8]}"
    try:
        token = await report_access.create_report_token(redis, submission_id)
        assert token is not None

        resolved_once = await report_access.resolve_report_token(redis, token)
        assert resolved_once == submission_id

        # multi-use: unlike a password-reset token, a report link must
        # still resolve the second time -- GET, not GETDEL.
        resolved_again = await report_access.resolve_report_token(redis, token)
        assert resolved_again == submission_id
    finally:
        await redis.aclose()


def test_create_and_resolve_multiple_times() -> None:
    asyncio.run(_scenario_create_and_resolve_multiple_times())


async def _scenario_unknown_token_rejected() -> None:
    redis = await _redis()
    try:
        resolved = await report_access.resolve_report_token(redis, "not-a-real-token")
        assert resolved is None
    finally:
        await redis.aclose()


def test_unknown_token_is_rejected() -> None:
    asyncio.run(_scenario_unknown_token_rejected())


async def _scenario_expired_token_rejected() -> None:
    redis = await _redis()
    submission_id = f"sub-reportaccess-smoke-{uuid4().hex[:8]}"
    try:
        token = await report_access.create_report_token(redis, submission_id)
        assert token is not None
        # Real expiry, not a mocked clock -- same "shrink the real TTL"
        # technique as password_reset.py's own expiry test.
        key = report_access._token_key(token)
        await redis.expire(key, 0)
        await asyncio.sleep(0.2)

        resolved = await report_access.resolve_report_token(redis, token)
        assert resolved is None
    finally:
        await redis.aclose()


def test_expired_token_is_rejected() -> None:
    asyncio.run(_scenario_expired_token_rejected())


async def _scenario_two_tokens_for_the_same_submission_are_independent() -> None:
    redis = await _redis()
    submission_id = f"sub-reportaccess-smoke-{uuid4().hex[:8]}"
    try:
        token_a = await report_access.create_report_token(redis, submission_id)
        token_b = await report_access.create_report_token(redis, submission_id)
        assert token_a is not None
        assert token_b is not None
        assert token_a != token_b

        resolved_a = await report_access.resolve_report_token(redis, token_a)
        resolved_b = await report_access.resolve_report_token(redis, token_b)
        assert resolved_a == submission_id
        assert resolved_b == submission_id
    finally:
        await redis.aclose()


def test_two_tokens_for_the_same_submission_are_independent() -> None:
    asyncio.run(_scenario_two_tokens_for_the_same_submission_are_independent())
