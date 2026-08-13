"""app/services/password_reset.py -- the admin-panel password-reset
token's real Redis-backed store. Real Redis throughout (same convention as
test_otp.py), marked smoke."""

import asyncio
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.core.config import get_settings
from app.services import password_reset

pytestmark = pytest.mark.smoke


async def _redis() -> Redis:
    return Redis.from_url(get_settings().redis_url)


async def _scenario_create_and_consume_once() -> None:
    redis = await _redis()
    user_id = f"usr-pwreset-smoke-{uuid4().hex[:8]}"
    try:
        token = await password_reset.create_reset_token(redis, user_id, "reset-test@example.com")
        assert token is not None

        resolved = await password_reset.consume_reset_token(redis, token)
        assert resolved == user_id

        # single-use: the exact same token must never resolve a second time
        resolved_again = await password_reset.consume_reset_token(redis, token)
        assert resolved_again is None
    finally:
        await redis.aclose()


def test_create_and_consume_once() -> None:
    asyncio.run(_scenario_create_and_consume_once())


async def _scenario_unknown_token_rejected() -> None:
    redis = await _redis()
    try:
        resolved = await password_reset.consume_reset_token(redis, "not-a-real-token")
        assert resolved is None
    finally:
        await redis.aclose()


def test_unknown_token_is_rejected() -> None:
    asyncio.run(_scenario_unknown_token_rejected())


async def _scenario_expired_token_rejected() -> None:
    redis = await _redis()
    user_id = f"usr-pwreset-smoke-{uuid4().hex[:8]}"
    try:
        token = await password_reset.create_reset_token(redis, user_id, "reset-test@example.com")
        assert token is not None
        # Real expiry, not a mocked clock -- overwrite the real TTL to make
        # the test fast without faking anything about consume_reset_token
        # itself, same "shrink the real TTL" technique as otp.py's own tests
        # for its cooldown/resend windows.
        key = password_reset._token_key(token)
        await redis.expire(key, 0)
        await asyncio.sleep(0.2)

        resolved = await password_reset.consume_reset_token(redis, token)
        assert resolved is None
    finally:
        await redis.aclose()


def test_expired_token_is_rejected() -> None:
    asyncio.run(_scenario_expired_token_rejected())


async def _scenario_two_tokens_for_the_same_user_are_independent() -> None:
    redis = await _redis()
    user_id = f"usr-pwreset-smoke-{uuid4().hex[:8]}"
    try:
        token_a = await password_reset.create_reset_token(redis, user_id, "reset-test@example.com")
        token_b = await password_reset.create_reset_token(redis, user_id, "reset-test@example.com")
        assert token_a is not None
        assert token_b is not None
        assert token_a != token_b

        # consuming the newer one must not invalidate the older one -- each
        # token is its own independent key, no "latest token wins" logic
        resolved_b = await password_reset.consume_reset_token(redis, token_b)
        assert resolved_b == user_id
        resolved_a = await password_reset.consume_reset_token(redis, token_a)
        assert resolved_a == user_id
    finally:
        await redis.aclose()


def test_two_tokens_for_the_same_user_are_independent() -> None:
    asyncio.run(_scenario_two_tokens_for_the_same_user_are_independent())
