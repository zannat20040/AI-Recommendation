"""The Gemini per-minute budget shared through Redis."""

import asyncio
import time
from uuid import uuid4

from app.core.config import Settings, get_settings
from app.services.llm_rate_limiter import RedisSlidingWindowRateLimiter, shared_gemini_limiter


def _limiter(name: str, url: str | None = None) -> RedisSlidingWindowRateLimiter:
    return RedisSlidingWindowRateLimiter(
        url or get_settings().redis_url, name, max_calls=2, period_seconds=0.6
    )


async def _seconds(*limiters: RedisSlidingWindowRateLimiter) -> float:
    started = time.perf_counter()
    for limiter in limiters:
        await limiter.acquire()
    return time.perf_counter() - started


def test_two_processes_share_one_budget() -> None:
    name = f"test-rate:{uuid4().hex}"
    first, second = _limiter(name), _limiter(name)
    # two calls fit; the third, from the other limiter, has to wait for the window
    assert asyncio.run(_seconds(first, second)) < 0.4
    assert asyncio.run(_seconds(second)) >= 0.4


def test_different_keys_do_not_share() -> None:
    used = _limiter(f"test-rate:{uuid4().hex}")
    asyncio.run(_seconds(used, used))
    assert asyncio.run(_seconds(_limiter(f"test-rate:{uuid4().hex}"))) < 0.4


def test_without_redis_it_still_paces_inside_the_process() -> None:
    limiter = _limiter("test-rate:unreachable", url="redis://127.0.0.1:1/0")
    assert asyncio.run(_seconds(limiter, limiter, limiter)) >= 0.5


def test_the_api_key_is_never_part_of_the_redis_name() -> None:
    settings = Settings(gemini_shared_rate_limit=True)
    limiter = shared_gemini_limiter(settings, "llm", "very-secret-key")
    assert limiter is not None
    assert "very-secret-key" not in limiter.name
    assert limiter.name != shared_gemini_limiter(settings, "embed", "very-secret-key").name
    assert shared_gemini_limiter(Settings(gemini_shared_rate_limit=False), "llm", "k") is None
