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
    verify_password,
)
from app.core.config import get_settings
from app.main import app
from app.services import admin_users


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
