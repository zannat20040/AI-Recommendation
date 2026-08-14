"""Pre-deploy cost-protection fix: per-IP fixed-window rate limiter.

Unit tests exercise the module directly against isolated fake Redis clients
(no shared state, no real network) -- the primary, thorough coverage.
Integration tests hit the real routes via TestClient against the real local
Redis (same convention test_matching.py's own /matching/search route tests
already use), but each uses its own unique X-Forwarded-For address so its
counter can never collide with another test's, another test FILE's, or a
prior run's leftover state within the same 10-minute window.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import redis as sync_redis
from fastapi import HTTPException
from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.main import app
from app.services.matching import MatchResult
from app.services.rate_limit import (
    RATE_LIMIT_DETAIL,
    _check_and_increment,
    _client_ip,
    _rate_limit_key,
    rate_limiter,
)
from app.services.student_submissions import (
    ExtractedFieldsResponse,
    SubmitDocumentsMetadata,
    SubmitDocumentsResponse,
)
from app.services.widget import StudentProfilePayload, WidgetSubmissionResponse


class _FakeRedis:
    """Just enough of redis.asyncio for a fixed-window counter: incr, expire."""

    def __init__(self) -> None:
        self.store: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    async def expire(self, key: str, seconds: int) -> None:
        self.ttls[key] = seconds


class _FailingRedis:
    async def incr(self, key: str) -> int:
        raise RedisError("simulated redis outage")

    async def expire(self, key: str, seconds: int) -> None:
        raise RedisError("simulated redis outage")


def _fake_request(headers: dict[str, str], client_host: str | None) -> SimpleNamespace:
    """Minimal stand-in for fastapi.Request -- only .headers.get and .client.host are read."""
    return SimpleNamespace(
        headers=SimpleNamespace(get=headers.get),
        client=SimpleNamespace(host=client_host) if client_host is not None else None,
    )


# ── _check_and_increment: the core fixed-window logic, real Redis not needed ──


def test_allows_requests_up_to_the_limit() -> None:
    redis = _FakeRedis()
    for _ in range(5):
        assert asyncio.run(_check_and_increment(redis, "k", limit=5, window_seconds=60)) is True


def test_blocks_the_request_that_exceeds_the_limit() -> None:
    redis = _FakeRedis()
    for _ in range(5):
        asyncio.run(_check_and_increment(redis, "k", limit=5, window_seconds=60))
    assert asyncio.run(_check_and_increment(redis, "k", limit=5, window_seconds=60)) is False


def test_sets_expiry_only_on_the_first_increment_not_every_call() -> None:
    redis = _FakeRedis()
    asyncio.run(_check_and_increment(redis, "k", limit=5, window_seconds=60))
    assert redis.ttls == {"k": 60}
    redis.ttls.clear()
    asyncio.run(_check_and_increment(redis, "k", limit=5, window_seconds=60))
    assert redis.ttls == {}  # second call must NOT re-arm the TTL


def test_different_keys_have_independent_budgets() -> None:
    redis = _FakeRedis()
    for _ in range(5):
        asyncio.run(_check_and_increment(redis, "ip-a", limit=5, window_seconds=60))
    assert asyncio.run(_check_and_increment(redis, "ip-a", limit=5, window_seconds=60)) is False
    # a different key (different IP) has never been touched -- fully separate budget
    assert asyncio.run(_check_and_increment(redis, "ip-b", limit=5, window_seconds=60)) is True


def test_fails_open_when_redis_is_unavailable() -> None:
    redis = _FailingRedis()
    # even called far more times than any real limit would allow
    for _ in range(50):
        assert asyncio.run(_check_and_increment(redis, "k", limit=5, window_seconds=60)) is True


# ── _client_ip: X-Forwarded-For preferred, request.client.host fallback ──


def test_client_ip_prefers_x_forwarded_for() -> None:
    request = _fake_request({"x-forwarded-for": "203.0.113.5, 10.0.0.1"}, client_host="127.0.0.1")
    assert _client_ip(request) == "203.0.113.5"


def test_client_ip_falls_back_to_request_client_host() -> None:
    request = _fake_request({}, client_host="127.0.0.1")
    assert _client_ip(request) == "127.0.0.1"


def test_client_ip_prefers_x_real_ip_over_x_forwarded_for() -> None:
    # nginx sets both: X-Real-IP via proxy_set_header (replaces, trustworthy),
    # X-Forwarded-For via $proxy_add_x_forwarded_for (appends, spoofable).
    request = _fake_request(
        {"x-real-ip": "203.0.113.9", "x-forwarded-for": "6.6.6.6, 203.0.113.9"},
        client_host="127.0.0.1",
    )
    assert _client_ip(request) == "203.0.113.9"


def test_client_ip_ignores_a_forged_x_forwarded_for_when_x_real_ip_is_present() -> None:
    # The real spoofing scenario (2026-08-02): an attacker's own request to
    # nginx carries a forged X-Forwarded-For. nginx's $proxy_add_x_forwarded_for
    # APPENDS the real observed IP rather than replacing the forged one, so
    # the header arriving here is "6.6.6.6, <real ip>" -- the leftmost entry
    # is attacker-controlled. X-Real-IP (nginx's own, un-spoofable) must win.
    request = _fake_request(
        {"x-real-ip": "203.0.113.9", "x-forwarded-for": "6.6.6.6, 203.0.113.9"},
        client_host="127.0.0.1",
    )
    assert _client_ip(request) != "6.6.6.6"
    assert _client_ip(request) == "203.0.113.9"


# ── rate_limiter() dependency factory, directly (no HTTP) ──


def test_rate_limiter_dependency_scopes_are_independent() -> None:
    redis = _FakeRedis()

    async def call(scope: str, limit: int) -> None:
        dependency = rate_limiter(scope, limit, window_seconds=60)
        request = SimpleNamespace(
            headers=SimpleNamespace(get=lambda k: None),
            client=SimpleNamespace(host="127.0.0.1"),
            app=SimpleNamespace(state=SimpleNamespace(clients=SimpleNamespace(redis=redis))),
        )
        await dependency(request)

    for _ in range(3):
        asyncio.run(call("scope_a", limit=3))
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(call("scope_a", limit=3))
    assert exc_info.value.status_code == 429

    # scope_b has never been touched -- fully independent, still allowed
    asyncio.run(call("scope_b", limit=3))


# ── route integration: real TestClient, real local Redis, unique per-test IPs ──

_CORE_FIELDS = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": "+1 234 567 8900",
    "previous_major": "Computer Science",
    "previous_degree_level": "BSc",
    "desired_degree_level": "masters",
    "priority": "low",
}


def _fake_search(engine: object, settings: object, redis: object, payload: object) -> MatchResult:
    return MatchResult(path="no_match", message="none found")


async def _fake_search_async(*args: object, **kwargs: object) -> MatchResult:
    return _fake_search(*args, **kwargs)  # type: ignore[arg-type]


def _reset_rate_limit(scope: str, ip: str) -> None:
    """These integration tests hit the REAL local Redis (same convention
    test_matching.py's own route tests already use) -- delete this test's
    own key first so re-running the suite within the same 10-minute window
    never inherits a leftover count from a prior run. Uses a plain SYNC
    redis-py connection, not the app's own async client -- reusing an
    async client across a separate asyncio.run() call hits a real "Event
    loop is closed" error (the client's connection is bound to whichever
    loop TestClient's own request cycle opened, not this one)."""
    conn = sync_redis.Redis.from_url(get_settings().redis_url)
    try:
        conn.delete(_rate_limit_key(scope, ip))
    finally:
        conn.close()


@pytest.mark.enforce_rate_limits
def test_matching_search_returns_429_after_the_real_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.api.routes.matching.search", _fake_search_async)
    headers = {"X-Forwarded-For": "203.0.113.10"}  # unique to this test, never reused elsewhere

    with TestClient(app) as client:
        _reset_rate_limit("matching_search", "203.0.113.10")
        for _ in range(20):  # MATCHING_SEARCH_LIMIT
            response = client.post("/matching/search", json=_CORE_FIELDS, headers=headers)
            assert response.status_code == 200
        blocked = client.post("/matching/search", json=_CORE_FIELDS, headers=headers)

    assert blocked.status_code == 429
    assert blocked.json()["detail"] == RATE_LIMIT_DETAIL


@pytest.mark.enforce_rate_limits
def test_matching_search_different_ip_is_unaffected_by_another_ips_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.api.routes.matching.search", _fake_search_async)

    with TestClient(app) as client:
        exhausted = {"X-Forwarded-For": "203.0.113.11"}
        _reset_rate_limit("matching_search", "203.0.113.11")
        _reset_rate_limit("matching_search", "203.0.113.12")
        for _ in range(20):
            client.post("/matching/search", json=_CORE_FIELDS, headers=exhausted)
        assert (
            client.post("/matching/search", json=_CORE_FIELDS, headers=exhausted).status_code == 429
        )

        # a real single legitimate user behind a DIFFERENT IP is completely unaffected
        fresh = {"X-Forwarded-For": "203.0.113.12"}
        response = client.post("/matching/search", json=_CORE_FIELDS, headers=fresh)

    assert response.status_code == 200


@pytest.mark.enforce_rate_limits
def test_matching_search_fails_open_on_a_real_simulated_redis_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.api.routes.matching.search", _fake_search_async)
    headers = {"X-Forwarded-For": "203.0.113.13"}

    with TestClient(app) as client:

        async def failing_incr(key: str, *args: object, **kwargs: object) -> int:
            raise RedisError("simulated redis outage")

        monkeypatch.setattr(client.app.state.clients.redis, "incr", failing_incr)

        # far more than the real limit -- every one must still succeed, since
        # a rate-limiter check failure must never block a real student
        responses = [
            client.post("/matching/search", json=_CORE_FIELDS, headers=headers) for _ in range(25)
        ]

    assert all(r.status_code == 200 for r in responses)


def _submit_documents_metadata() -> SubmitDocumentsMetadata:
    return SubmitDocumentsMetadata(
        name="Jane Doe",
        email="jane@example.com",
        phone="+1 234 567 8900",
        consent_to_contact=False,
        cgpa_scale=4,
        desired_degree_level="masters",
    )


def _fake_submit_documents_response() -> SubmitDocumentsResponse:
    return SubmitDocumentsResponse(
        submission_id="sub-x",
        classification=WidgetSubmissionResponse(status="classified", assigned_categories=["A"]),
        extracted_fields=ExtractedFieldsResponse(),
    )


async def _fake_submit_documents(*args: object, **kwargs: object) -> SubmitDocumentsResponse:
    return _fake_submit_documents_response()


@pytest.mark.enforce_rate_limits
def test_submit_documents_returns_429_after_the_real_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.api.routes.widget.submit_documents_service", _fake_submit_documents)
    headers = {"X-Forwarded-For": "203.0.113.20"}

    with TestClient(app) as client:
        _reset_rate_limit("submit_documents", "203.0.113.20")
        for _ in range(5):  # SUBMIT_DOCUMENTS_LIMIT
            response = client.post(
                "/widget/submit-documents",
                files=[("files", ("transcript.txt", b"some text", "text/plain"))],
                data={"metadata": _submit_documents_metadata().model_dump_json()},
                headers=headers,
            )
            assert response.status_code == 200
        blocked = client.post(
            "/widget/submit-documents",
            files=[("files", ("transcript.txt", b"some text", "text/plain"))],
            data={"metadata": _submit_documents_metadata().model_dump_json()},
            headers=headers,
        )

    assert blocked.status_code == 429
    assert blocked.json()["detail"] == RATE_LIMIT_DETAIL


@pytest.mark.enforce_rate_limits
def test_submit_documents_single_real_user_flow_is_unaffected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real student uploading once, well under the limit, sees zero difference."""
    monkeypatch.setattr("app.api.routes.widget.submit_documents_service", _fake_submit_documents)
    headers = {"X-Forwarded-For": "203.0.113.21"}

    with TestClient(app) as client:
        _reset_rate_limit("submit_documents", "203.0.113.21")
        response = client.post(
            "/widget/submit-documents",
            files=[("files", ("transcript.txt", b"some text", "text/plain"))],
            data={"metadata": _submit_documents_metadata().model_dump_json()},
            headers=headers,
        )

    assert response.status_code == 200
    assert response.json()["submission_id"] == "sub-x"


def _minimal_profile_payload() -> dict[str, object]:
    return StudentProfilePayload(
        name="Jane Doe",
        email="jane@example.com",
        phone="+1 234 567 8900",
        previous_major="Computer Science",
        previous_degree_level="BSc",
        cgpa=3.5,
        cgpa_scale=4.0,
        desired_degree_level="masters",
        priority="low",
    ).model_dump(mode="json")


async def _fake_persist_chat_submission(*args: object, **kwargs: object) -> None:
    return None


@pytest.mark.enforce_rate_limits
def test_submit_profile_returns_429_after_the_real_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.api.routes.widget.persist_chat_submission", _fake_persist_chat_submission
    )
    headers = {"X-Forwarded-For": "203.0.113.30"}
    payload = _minimal_profile_payload()

    with TestClient(app) as client:
        _reset_rate_limit("submit_profile", "203.0.113.30")
        for _ in range(20):  # SUBMIT_PROFILE_LIMIT
            response = client.post("/widget/submit-profile", json=payload, headers=headers)
            assert response.status_code == 200
        blocked = client.post("/widget/submit-profile", json=payload, headers=headers)

    assert blocked.status_code == 429
    assert blocked.json()["detail"] == RATE_LIMIT_DETAIL


@pytest.mark.enforce_rate_limits
def test_submit_profile_single_real_user_flow_is_unaffected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real student submitting once, well under the limit, sees zero difference."""
    monkeypatch.setattr(
        "app.api.routes.widget.persist_chat_submission", _fake_persist_chat_submission
    )
    headers = {"X-Forwarded-For": "203.0.113.31"}

    with TestClient(app) as client:
        _reset_rate_limit("submit_profile", "203.0.113.31")
        response = client.post(
            "/widget/submit-profile", json=_minimal_profile_payload(), headers=headers
        )

    assert response.status_code == 200
