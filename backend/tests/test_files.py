"""app.api.routes.files -- POST /files/upload. Real per-user RBAC
(files:write, migration 54b86bdbec58), same conftest.py admin-login bypass
every other admin-panel route test relies on (the fixture user's role_id=
'admin' has every real permission, files:write included). The real R2
network call is mocked at the minio client boundary (see test_file_storage
.py's own comment on why not an httpx layer) -- this test file only proves
the ROUTE's own wiring (permission gate, multipart handling, error
mapping), not the storage backend itself."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.admin_auth import create_session, hash_password
from app.core.config import get_settings
from app.main import app
from app.services import file_storage


def _patch_upload(monkeypatch: pytest.MonkeyPatch, fake_upload: Any) -> None:
    def fake_get_file_storage(settings: object, redis: object = None) -> object:
        return object()  # never touched directly; upload_file is patched below

    monkeypatch.setattr("app.api.routes.files.get_file_storage", fake_get_file_storage)
    monkeypatch.setattr("app.api.routes.files.upload_file", fake_upload)


def test_upload_returns_a_real_url_and_size(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_upload(storage: object, data: bytes, filename: str, content_type: str):
        assert filename == "photo.png"
        assert content_type == "image/png"
        return ("uploads/abc123.png", "https://pub-x.r2.dev/uploads/abc123.png", len(data))

    _patch_upload(monkeypatch, fake_upload)

    with TestClient(app) as client:
        response = client.post(
            "/files/upload", files={"file": ("photo.png", b"fake png bytes", "image/png")}
        )

    assert response.status_code == 201
    body = response.json()
    assert body["url"] == "https://pub-x.r2.dev/uploads/abc123.png"
    assert body["key"] == "uploads/abc123.png"
    assert body["size_bytes"] == len(b"fake png bytes")


@pytest.mark.enforce_admin_auth
def test_upload_rejects_a_missing_session() -> None:
    with TestClient(app) as client:
        response = client.post("/files/upload", files={"file": ("x.txt", b"x", "text/plain")})
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_upload_rejects_a_role_without_files_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """A restricted role (no files:write) must get a real 403, not a
    silent pass -- require_permission does a real DB lookup, no hardcoded
    role check (same proof style as test_admin_auth.py's own
    test_a_restricted_role_cannot_reach_a_permission_it_lacks)."""
    role_id = f"no-files-role-{uuid4().hex[:8]}"
    email = f"no-files-{uuid4().hex[:8]}@example.com"

    async def setup() -> str:
        engine = create_async_engine(get_settings().database_url)
        redis = Redis.from_url(get_settings().redis_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("INSERT INTO admin_roles (role_id, display_name) VALUES (:r, 'No Files')"),
                    {"r": role_id},
                )
                user_id = f"usr-{uuid4().hex[:12]}"
                await conn.execute(
                    text(
                        "INSERT INTO admin_users (user_id, email, password_hash, role_id) "
                        "VALUES (:uid, :email, :hash, :role)"
                    ),
                    {
                        "uid": user_id,
                        "email": email,
                        "hash": hash_password("a-real-password-123"),
                        "role": role_id,
                    },
                )
            return await create_session(redis, user_id)
        finally:
            await engine.dispose()
            await redis.aclose()

    async def cleanup(user_id_email: str) -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM admin_users WHERE email = :email"), {"email": user_id_email}
                )
                await conn.execute(
                    text("DELETE FROM admin_roles WHERE role_id = :r"), {"r": role_id}
                )
        finally:
            await engine.dispose()

    token = asyncio.run(setup())
    try:
        with TestClient(app) as client:
            response = client.post(
                "/files/upload",
                files={"file": ("x.txt", b"x", "text/plain")},
                headers={"X-Admin-Session": token},
            )
        assert response.status_code == 403
    finally:
        asyncio.run(cleanup(email))


def test_upload_returns_503_when_r2_is_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    def raising_get_file_storage(settings: object, redis: object = None) -> object:
        raise file_storage.FileStorageNotConfiguredError("R2_ACCOUNT_ID")

    monkeypatch.setattr("app.api.routes.files.get_file_storage", raising_get_file_storage)

    with TestClient(app) as client:
        response = client.post("/files/upload", files={"file": ("x.txt", b"hello", "text/plain")})
    assert response.status_code == 503


def test_upload_returns_422_when_the_file_is_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    async def raising_upload(storage: object, data: bytes, filename: str, content_type: str):
        raise file_storage.FileTooLargeError(len(data))

    _patch_upload(monkeypatch, raising_upload)

    with TestClient(app) as client:
        response = client.post(
            "/files/upload", files={"file": ("big.bin", b"x" * 10, "application/octet-stream")}
        )
    assert response.status_code == 422
