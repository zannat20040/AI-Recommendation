"""app.core.admin_auth (password hashing, Redis-backed sessions,
get_current_admin_user, require_permission) and app.api.routes.admin_auth
(login/logout). Real Postgres + Redis throughout -- same convention as
test_rate_limit.py's own route-integration tests.

Every async DB/Redis call below opens its OWN engine/client inside its OWN
asyncio.run() -- never reused across a separate asyncio.run() boundary
(a real "Event loop is closed" error otherwise, same class of issue
pull_prod_data.py's own comments document for exactly this reason)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.admin_auth import (
    create_session,
    delete_session,
    get_current_admin_user,
    hash_password,
    require_permission,
    revoke_all_sessions,
    verify_password,
)
from app.core.config import get_settings
from app.main import app
from app.services import admin_users, password_reset


def _fresh_engine():
    return create_async_engine(get_settings().database_url)


# ── password hashing ──────────────────────────────────────────────────


def test_hash_and_verify_round_trip() -> None:
    hashed = hash_password("a-real-password-123")
    assert verify_password("a-real-password-123", hashed) is True


def test_verify_rejects_wrong_password() -> None:
    hashed = hash_password("a-real-password-123")
    assert verify_password("totally-wrong", hashed) is False


def test_hash_is_never_the_plaintext() -> None:
    hashed = hash_password("a-real-password-123")
    assert "a-real-password-123" not in hashed


# ── real DB fixture -- fully self-contained, no cross-loop engine reuse ─


@pytest.fixture
def test_admin_user():
    email = f"test-{uuid4().hex[:8]}@example.com"

    async def _create():
        engine = _fresh_engine()
        try:
            return await admin_users.create_user(engine, email, "a-real-password-123", "admin")
        finally:
            await engine.dispose()

    user = asyncio.run(_create())
    yield user

    async def _delete():
        engine = _fresh_engine()
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM admin_users WHERE user_id = :user_id"),
                    {"user_id": user.user_id},
                )
        finally:
            await engine.dispose()

    asyncio.run(_delete())


# ── get_current_admin_user / require_permission, direct (no HTTP) ──────


def test_get_current_admin_user_resolves_a_real_session(test_admin_user) -> None:
    async def run() -> None:
        engine = _fresh_engine()
        redis = Redis.from_url(get_settings().redis_url)
        try:
            token = await create_session(redis, test_admin_user.user_id)
            request = SimpleNamespace(
                headers=SimpleNamespace(get=lambda k: token if k == "x-admin-session" else None),
                app=SimpleNamespace(
                    state=SimpleNamespace(clients=SimpleNamespace(engine=engine, redis=redis))
                ),
            )
            user = await get_current_admin_user(request)
            assert user.user_id == test_admin_user.user_id
            await delete_session(redis, token)
        finally:
            await redis.aclose()
            await engine.dispose()

    asyncio.run(run())


def test_get_current_admin_user_rejects_missing_header() -> None:
    async def run() -> None:
        request = SimpleNamespace(
            headers=SimpleNamespace(get=lambda k: None),
            app=SimpleNamespace(
                state=SimpleNamespace(clients=SimpleNamespace(engine=None, redis=None))
            ),
        )
        with pytest.raises(HTTPException) as exc_info:
            await get_current_admin_user(request)
        assert exc_info.value.status_code == 401

    asyncio.run(run())


def test_get_current_admin_user_rejects_unknown_token() -> None:
    async def run() -> None:
        redis = Redis.from_url(get_settings().redis_url)
        try:
            request = SimpleNamespace(
                headers=SimpleNamespace(
                    get=lambda k: "not-a-real-token" if k == "x-admin-session" else None
                ),
                app=SimpleNamespace(
                    state=SimpleNamespace(clients=SimpleNamespace(engine=None, redis=redis))
                ),
            )
            with pytest.raises(HTTPException) as exc_info:
                await get_current_admin_user(request)
            assert exc_info.value.status_code == 401
        finally:
            await redis.aclose()

    asyncio.run(run())


def test_revoke_all_sessions_kills_every_session_for_that_user(test_admin_user) -> None:
    async def run() -> None:
        redis = Redis.from_url(get_settings().redis_url)
        try:
            token_a = await create_session(redis, test_admin_user.user_id)
            token_b = await create_session(redis, test_admin_user.user_id)

            await revoke_all_sessions(redis, test_admin_user.user_id)

            assert await redis.get(f"admin_session:{token_a}") is None
            assert await redis.get(f"admin_session:{token_b}") is None
        finally:
            await redis.aclose()

    asyncio.run(run())


def test_revoke_all_sessions_does_not_touch_a_different_users_session(
    test_admin_user,
) -> None:
    async def run() -> None:
        redis = Redis.from_url(get_settings().redis_url)
        try:
            other_token = await create_session(redis, "usr-someone-else")
            my_token = await create_session(redis, test_admin_user.user_id)

            await revoke_all_sessions(redis, test_admin_user.user_id)

            assert await redis.get(f"admin_session:{my_token}") is None
            assert await redis.get(f"admin_session:{other_token}") == b"usr-someone-else"
            await redis.delete(
                f"admin_session:{other_token}", "admin_sessions_by_user:usr-someone-else"
            )
        finally:
            await redis.aclose()

    asyncio.run(run())


def test_logout_removes_the_token_from_the_users_session_set(test_admin_user) -> None:
    """delete_session (logout) must also SREM the secondary index, or a
    revoke_all_sessions call later would try to DEL an already-gone session
    key for every stale entry left behind -- harmless, but worth confirming
    the set is actually kept tidy rather than growing unboundedly."""

    async def run() -> None:
        redis = Redis.from_url(get_settings().redis_url)
        try:
            token = await create_session(redis, test_admin_user.user_id)
            await delete_session(redis, token)
            members = await redis.smembers(f"admin_sessions_by_user:{test_admin_user.user_id}")
            assert token.encode() not in members
        finally:
            await redis.aclose()

    asyncio.run(run())


def test_require_permission_allows_a_role_that_has_it(test_admin_user) -> None:
    async def run() -> None:
        engine = _fresh_engine()
        try:
            dep = require_permission("universities:write")
            request = SimpleNamespace(
                app=SimpleNamespace(state=SimpleNamespace(clients=SimpleNamespace(engine=engine)))
            )
            result = await dep(request, test_admin_user)
            assert result is test_admin_user
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_require_permission_rejects_an_unknown_permission_key(test_admin_user) -> None:
    async def run() -> None:
        engine = _fresh_engine()
        try:
            dep = require_permission("this-permission-does-not-exist")
            request = SimpleNamespace(
                app=SimpleNamespace(state=SimpleNamespace(clients=SimpleNamespace(engine=engine)))
            )
            with pytest.raises(HTTPException) as exc_info:
                await dep(request, test_admin_user)
            assert exc_info.value.status_code == 403
        finally:
            await engine.dispose()

    asyncio.run(run())


# ── login/logout routes, real HTTP round-trip ───────────────────────────


@pytest.mark.enforce_admin_auth
def test_login_succeeds_with_real_credentials(test_admin_user) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/admin-auth/login",
            json={"email": test_admin_user.email, "password": "a-real-password-123"},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["email"] == test_admin_user.email
    assert body["role_id"] == "admin"
    assert len(body["session_token"]) > 20


@pytest.mark.enforce_admin_auth
def test_login_rejects_wrong_password(test_admin_user) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/admin-auth/login", json={"email": test_admin_user.email, "password": "wrong-password"}
        )
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_login_rejects_unknown_email_identically_to_wrong_password() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/admin-auth/login",
            json={"email": "nobody-real@example.com", "password": "whatever123"},
        )
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_a_real_session_token_actually_unlocks_a_gated_route(test_admin_user) -> None:
    with TestClient(app) as client:
        login = client.post(
            "/admin-auth/login",
            json={"email": test_admin_user.email, "password": "a-real-password-123"},
        )
        token = login.json()["session_token"]
        # universities:read -- real gated route, real session, no shared secret anywhere
        response = client.get("/universities", headers={"X-Admin-Session": token})
    assert response.status_code == 200


@pytest.mark.enforce_admin_auth
def test_logout_invalidates_the_session(test_admin_user) -> None:
    with TestClient(app) as client:
        login = client.post(
            "/admin-auth/login",
            json={"email": test_admin_user.email, "password": "a-real-password-123"},
        )
        token = login.json()["session_token"]
        logout = client.post("/admin-auth/logout", json={"session_token": token})
        assert logout.status_code == 204
        response = client.get("/universities", headers={"X-Admin-Session": token})
    assert response.status_code == 401


# ── GET /admin-auth/me (RouteGuard.tsx's own permission source) ────────


@pytest.mark.enforce_admin_auth
def test_me_returns_the_real_role_and_permissions(test_admin_user) -> None:
    with TestClient(app) as client:
        login = client.post(
            "/admin-auth/login",
            json={"email": test_admin_user.email, "password": "a-real-password-123"},
        )
        token = login.json()["session_token"]
        response = client.get("/admin-auth/me", headers={"X-Admin-Session": token})
    assert response.status_code == 200
    body = response.json()
    assert body["email"] == test_admin_user.email
    assert body["role_id"] == "admin"
    # Real DB lookup, not a hardcoded list -- the seeded 'admin' role has all
    # 8 real keys (see migration 87f986ff1b35), universities:read is one of them.
    assert "universities:read" in body["permission_keys"]
    assert "admin:manage_users" in body["permission_keys"]


@pytest.mark.enforce_admin_auth
def test_me_rejects_missing_session() -> None:
    with TestClient(app) as client:
        response = client.get("/admin-auth/me")
    assert response.status_code == 401


# ── POST /admin-auth/reset-password (the emailed link's landing action) ─


def _create_real_reset_token(user_id: str) -> str:
    async def run() -> str:
        redis = Redis.from_url(get_settings().redis_url)
        try:
            token = await password_reset.create_reset_token(redis, user_id, "unused@example.com")
            assert token is not None
            return token
        finally:
            await redis.aclose()

    return asyncio.run(run())


@pytest.mark.enforce_admin_auth
def test_reset_password_updates_the_real_login_credential(test_admin_user) -> None:
    token = _create_real_reset_token(test_admin_user.user_id)
    with TestClient(app) as client:
        reset = client.post(
            "/admin-auth/reset-password",
            json={"token": token, "new_password": "a-brand-new-password-456"},
        )
        assert reset.status_code == 200
        assert reset.json() == {"ok": True}

        old_login = client.post(
            "/admin-auth/login",
            json={"email": test_admin_user.email, "password": "a-real-password-123"},
        )
        new_login = client.post(
            "/admin-auth/login",
            json={"email": test_admin_user.email, "password": "a-brand-new-password-456"},
        )
    assert old_login.status_code == 401
    assert new_login.status_code == 200


@pytest.mark.enforce_admin_auth
def test_reset_password_token_cannot_be_reused(test_admin_user) -> None:
    token = _create_real_reset_token(test_admin_user.user_id)
    with TestClient(app) as client:
        first = client.post(
            "/admin-auth/reset-password",
            json={"token": token, "new_password": "a-brand-new-password-456"},
        )
        second = client.post(
            "/admin-auth/reset-password",
            json={"token": token, "new_password": "yet-another-password-789"},
        )
    assert first.status_code == 200
    assert second.status_code == 400


@pytest.mark.enforce_admin_auth
def test_reset_password_rejects_an_invalid_token() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/admin-auth/reset-password",
            json={"token": "not-a-real-token", "new_password": "a-brand-new-password-456"},
        )
    assert response.status_code == 400


@pytest.mark.enforce_admin_auth
def test_reset_password_rejects_a_weak_new_password(test_admin_user) -> None:
    token = _create_real_reset_token(test_admin_user.user_id)
    with TestClient(app) as client:
        response = client.post(
            "/admin-auth/reset-password", json={"token": token, "new_password": "short"}
        )
    assert response.status_code == 422


@pytest.mark.enforce_admin_auth
def test_reset_password_revokes_a_session_created_before_the_reset(test_admin_user) -> None:
    """The real security property requirement #... (session hijack) asks
    for: a session token issued before the reset must not silently survive
    it."""
    with TestClient(app) as client:
        login = client.post(
            "/admin-auth/login",
            json={"email": test_admin_user.email, "password": "a-real-password-123"},
        )
        old_session_token = login.json()["session_token"]
        still_works_before_reset = client.get(
            "/universities", headers={"X-Admin-Session": old_session_token}
        )

        reset_token = _create_real_reset_token(test_admin_user.user_id)
        reset = client.post(
            "/admin-auth/reset-password",
            json={"token": reset_token, "new_password": "a-brand-new-password-456"},
        )

        broken_after_reset = client.get(
            "/universities", headers={"X-Admin-Session": old_session_token}
        )
    assert still_works_before_reset.status_code == 200
    assert reset.status_code == 200
    assert broken_after_reset.status_code == 401


# ── forgot-password (public self-service entry point) ──────────────────


@pytest.mark.enforce_admin_auth
def test_forgot_password_sends_a_real_working_reset_link(
    test_admin_user, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: dict[str, str] = {}

    async def fake_send(settings: object, to_email: str, reset_url: str) -> None:
        sent["to_email"] = to_email
        sent["reset_url"] = reset_url

    monkeypatch.setattr(
        "app.api.routes.admin_auth.email_service.send_password_reset_email", fake_send
    )

    with TestClient(app) as client:
        response = client.post("/admin-auth/forgot-password", json={"email": test_admin_user.email})
        assert response.status_code == 200
        assert response.json() == {"ok": True}
        assert sent["to_email"] == test_admin_user.email

        token = sent["reset_url"].rsplit("token=", 1)[1]
        reset = client.post(
            "/admin-auth/reset-password",
            json={"token": token, "new_password": "a-brand-new-password-456"},
        )
    assert reset.status_code == 200


@pytest.mark.enforce_admin_auth
def test_forgot_password_unknown_email_returns_the_same_response_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = False

    async def fake_send(settings: object, to_email: str, reset_url: str) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(
        "app.api.routes.admin_auth.email_service.send_password_reset_email", fake_send
    )

    with TestClient(app) as client:
        response = client.post(
            "/admin-auth/forgot-password", json={"email": "no-such-admin@example.com"}
        )
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert called is False
