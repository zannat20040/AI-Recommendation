"""app.api.routes.admin_management -- users/roles/permissions CRUD, the
real UI-driven system an Admin-role user manages staff accounts and role
permissions through (never manual DB edits). Real Postgres throughout.

Uses the default conftest.py admin-auth bypass (the fixture user has
role_id='admin', which the RBAC migration seeds with 'admin:manage_users'
among every other real permission) for the CRUD-happy-path tests --
@pytest.mark.enforce_admin_auth is only needed where a test specifically
checks the 'admin:manage_users' gate itself."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import app


def _fresh_engine():
    return create_async_engine(get_settings().database_url)


@pytest.fixture
def cleanup_role():
    """Yields a function to register a role_id for teardown -- roles
    created via the API during a test are real rows, cleaned up after."""
    created: list[str] = []

    yield created.append

    async def _cleanup() -> None:
        if not created:
            return
        engine = _fresh_engine()
        try:
            async with engine.begin() as conn:
                for role_id in created:
                    await conn.execute(
                        text("DELETE FROM admin_role_permissions WHERE role_id = :r"),
                        {"r": role_id},
                    )
                    await conn.execute(
                        text("DELETE FROM admin_roles WHERE role_id = :r"), {"r": role_id}
                    )
        finally:
            await engine.dispose()

    asyncio.run(_cleanup())


@pytest.fixture
def cleanup_user():
    created: list[str] = []
    yield created.append

    async def _cleanup() -> None:
        if not created:
            return
        engine = _fresh_engine()
        try:
            async with engine.begin() as conn:
                for user_id in created:
                    await conn.execute(
                        text("DELETE FROM admin_users WHERE user_id = :u"), {"u": user_id}
                    )
        finally:
            await engine.dispose()

    asyncio.run(_cleanup())


# ── users ──────────────────────────────────────────────────────────────


def test_create_and_list_user(cleanup_user) -> None:
    email = f"crud-test-{uuid4().hex[:8]}@example.com"
    with TestClient(app) as client:
        create = client.post(
            "/admin-management/users",
            json={"email": email, "password": "a-real-password-123", "role_id": "admin"},
        )
        assert create.status_code == 201
        cleanup_user(create.json()["user_id"])

        listed = client.get("/admin-management/users")
    assert listed.status_code == 200
    assert any(u["email"] == email for u in listed.json())


def test_users_page_pages_filters_and_counts(cleanup_user) -> None:
    tok = uuid4().hex[:8]
    with TestClient(app) as client:
        before = client.get("/admin-management/users/page", params={"page_size": 1}).json()
        for i in range(3):
            created = client.post(
                "/admin-management/users",
                json={
                    "email": f"page-{tok}-{i}@example.com",
                    "password": "a-real-password-123",
                    "role_id": "admin",
                },
            )
            assert created.status_code == 201
            cleanup_user(created.json()["user_id"])

        page1 = client.get(
            "/admin-management/users/page", params={"search": tok, "page_size": 2}
        ).json()
        page2 = client.get(
            "/admin-management/users/page", params={"search": tok, "page_size": 2, "page": 2}
        ).json()
        assert page1["total"] == 3 and len(page1["items"]) == 2 and len(page2["items"]) == 1
        emails = [u["email"] for u in page1["items"] + page2["items"]]
        assert emails == [f"page-{tok}-{i}@example.com" for i in range(3)]  # creation order

        # a lone '%' is literal, not "match everything"
        assert (
            client.get("/admin-management/users/page", params={"search": "%"}).json()["total"] == 0
        )
        # role tab filter + true per-role badge counts (search-independent)
        by_role = client.get(
            "/admin-management/users/page", params={"role": "admin", "search": tok}
        ).json()
        assert by_role["total"] == 3
        assert by_role["counts_by_role"]["admin"] - before["counts_by_role"].get("admin", 0) == 3
        assert (
            client.get(
                "/admin-management/users/page", params={"role": "no-such-role", "search": tok}
            ).json()["total"]
            == 0
        )
        assert by_role["active"] - before["active"] == 3


@pytest.mark.parametrize("params", [{"page": 0}, {"page_size": 0}, {"page_size": 101}])
def test_users_page_rejects_bad_params(params: dict[str, int]) -> None:
    with TestClient(app) as client:
        assert client.get("/admin-management/users/page", params=params).status_code == 422


def test_create_user_rejects_a_weak_password(cleanup_user) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/admin-management/users",
            json={
                "email": f"weak-{uuid4().hex[:8]}@example.com",
                "password": "short",
                "role_id": "admin",
            },
        )
    assert response.status_code == 422


def test_create_user_rejects_a_duplicate_email(cleanup_user) -> None:
    email = f"dupe-test-{uuid4().hex[:8]}@example.com"
    with TestClient(app) as client:
        first = client.post(
            "/admin-management/users",
            json={"email": email, "password": "a-real-password-123", "role_id": "admin"},
        )
        cleanup_user(first.json()["user_id"])
        second = client.post(
            "/admin-management/users",
            json={"email": email, "password": "a-different-password-456", "role_id": "admin"},
        )
    assert second.status_code == 409


def test_create_user_rejects_an_unknown_role(cleanup_user) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/admin-management/users",
            json={
                "email": f"badrole-{uuid4().hex[:8]}@example.com",
                "password": "a-real-password-123",
                "role_id": "this-role-does-not-exist",
            },
        )
    assert response.status_code == 404


def test_update_user_can_disable_the_account(cleanup_user) -> None:
    with TestClient(app) as client:
        create = client.post(
            "/admin-management/users",
            json={
                "email": f"disable-test-{uuid4().hex[:8]}@example.com",
                "password": "a-real-password-123",
                "role_id": "admin",
            },
        )
        user_id = create.json()["user_id"]
        cleanup_user(user_id)

        update = client.patch(
            f"/admin-management/users/{user_id}", json={"role_id": "admin", "is_active": False}
        )
    assert update.status_code == 200
    assert update.json()["is_active"] is False


# ── Remove account (DELETE .../users/{id}) ────────────────────────────────


def test_delete_user_removes_the_account(cleanup_user) -> None:
    with TestClient(app) as client:
        create = client.post(
            "/admin-management/users",
            json={
                "email": f"delete-test-{uuid4().hex[:8]}@example.com",
                "password": "a-real-password-123",
                "role_id": "admin",
            },
        )
        user_id = create.json()["user_id"]
        cleanup_user(user_id)

        delete = client.delete(f"/admin-management/users/{user_id}")
        assert delete.status_code == 204

        listed = client.get("/admin-management/users")
    assert not any(u["user_id"] == user_id for u in listed.json())


def test_delete_user_rejects_an_unknown_user() -> None:
    with TestClient(app) as client:
        response = client.delete("/admin-management/users/usr-does-not-exist")
    assert response.status_code == 404


def test_delete_user_rejects_deleting_your_own_account() -> None:
    """The default bypass fixture (conftest.py) acts as usr-test-fixture01
    on every request -- deleting that exact id must be rejected before the
    service even runs (no real row needs to exist for this check)."""
    with TestClient(app) as client:
        response = client.delete("/admin-management/users/usr-test-fixture01")
    assert response.status_code == 409


# ── reset-password icon (POST .../reset-password) ────────────────────────


def test_trigger_password_reset_creates_a_real_token_without_a_real_email(
    cleanup_user, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real Redis token via the real service call, but the actual outbound
    email is mocked -- backend/.env has real EmailJS credentials configured
    (2026-08-06), so a naive test here would send a real email and burn
    real monthly quota on every single test run. This still proves the
    real thing that matters at this layer: a real user lookup, a real
    token, and a real reset_url handed to the send call."""
    sent: list[tuple[str, str]] = []

    async def fake_send(settings: object, to_email: str, reset_url: str) -> None:
        sent.append((to_email, reset_url))

    monkeypatch.setattr(
        "app.api.routes.admin_management.email_service.send_password_reset_email", fake_send
    )

    email = f"reset-trigger-{uuid4().hex[:8]}@example.com"
    with TestClient(app) as client:
        create = client.post(
            "/admin-management/users",
            json={"email": email, "password": "a-real-password-123", "role_id": "admin"},
        )
        user_id = create.json()["user_id"]
        cleanup_user(user_id)

        response = client.post(f"/admin-management/users/{user_id}/reset-password")

    assert response.status_code == 200
    assert response.json() == {"sent": True}
    assert len(sent) == 1
    assert sent[0][0] == email
    assert "/reset-password?token=" in sent[0][1]


def test_trigger_password_reset_rejects_an_unknown_user(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_send(settings: object, to_email: str, reset_url: str) -> None:
        raise AssertionError("must never be called for an unknown user")

    monkeypatch.setattr(
        "app.api.routes.admin_management.email_service.send_password_reset_email", fake_send
    )

    with TestClient(app) as client:
        response = client.post("/admin-management/users/usr-does-not-exist/reset-password")
    assert response.status_code == 404


# ── roles + permissions -- the real CRUD editor ─────────────────────────


def test_create_role_starts_with_zero_permissions(cleanup_role) -> None:
    role_id = f"test-role-{uuid4().hex[:8]}"
    cleanup_role(role_id)
    with TestClient(app) as client:
        response = client.post(
            "/admin-management/roles", json={"role_id": role_id, "display_name": "Test Role"}
        )
    assert response.status_code == 201
    assert response.json()["permission_keys"] == []


def test_create_role_rejects_a_duplicate_role_id(cleanup_role) -> None:
    role_id = f"test-role-{uuid4().hex[:8]}"
    cleanup_role(role_id)
    with TestClient(app) as client:
        client.post("/admin-management/roles", json={"role_id": role_id, "display_name": "First"})
        second = client.post(
            "/admin-management/roles", json={"role_id": role_id, "display_name": "Second"}
        )
    assert second.status_code == 409


def test_set_role_permissions_assigns_exactly_the_given_set(cleanup_role) -> None:
    role_id = f"test-role-{uuid4().hex[:8]}"
    cleanup_role(role_id)
    with TestClient(app) as client:
        client.post(
            "/admin-management/roles", json={"role_id": role_id, "display_name": "Counsellor"}
        )
        response = client.patch(
            f"/admin-management/roles/{role_id}/permissions",
            json={"permission_keys": ["records:read", "leads:read"]},
        )
    assert response.status_code == 200
    assert sorted(response.json()["permission_keys"]) == ["leads:read", "records:read"]


def test_set_role_permissions_rejects_an_unknown_key(cleanup_role) -> None:
    role_id = f"test-role-{uuid4().hex[:8]}"
    cleanup_role(role_id)
    with TestClient(app) as client:
        client.post(
            "/admin-management/roles", json={"role_id": role_id, "display_name": "Counsellor"}
        )
        response = client.patch(
            f"/admin-management/roles/{role_id}/permissions",
            json={"permission_keys": ["not-a-real-permission"]},
        )
    assert response.status_code == 422


def test_delete_role_succeeds_when_no_user_is_assigned(cleanup_role) -> None:
    role_id = f"test-role-{uuid4().hex[:8]}"
    cleanup_role(role_id)
    with TestClient(app) as client:
        client.post("/admin-management/roles", json={"role_id": role_id, "display_name": "Unused"})
        response = client.delete(f"/admin-management/roles/{role_id}")
    assert response.status_code == 204
    with TestClient(app) as client:
        listed = client.get("/admin-management/roles")
    assert not any(r["role_id"] == role_id for r in listed.json())


def test_delete_role_rejects_an_unknown_role() -> None:
    with TestClient(app) as client:
        response = client.delete("/admin-management/roles/this-role-does-not-exist")
    assert response.status_code == 404


def test_delete_role_blocked_while_a_real_user_is_assigned(cleanup_role, cleanup_user) -> None:
    """The real safety check (requirement #1/#2): a role with a real user
    still assigned to it must be BLOCKED, not silently deleted -- and the
    error message must name the real, current blocker (the user's email),
    not a generic refusal."""
    role_id = f"test-role-{uuid4().hex[:8]}"
    cleanup_role(role_id)
    email = f"role-in-use-{uuid4().hex[:8]}@example.com"

    with TestClient(app) as client:
        client.post("/admin-management/roles", json={"role_id": role_id, "display_name": "In Use"})
        created_user = client.post(
            "/admin-management/users",
            json={"email": email, "password": "a-real-password-123", "role_id": role_id},
        )
        cleanup_user(created_user.json()["user_id"])

        delete_attempt = client.delete(f"/admin-management/roles/{role_id}")
        assert delete_attempt.status_code == 409
        assert email in delete_attempt.json()["detail"]

        # the role must still be there -- a blocked delete is a real no-op,
        # not a partial/silent one
        still_listed = client.get("/admin-management/roles")
        assert any(r["role_id"] == role_id for r in still_listed.json())

        # reassign the blocking user to a different role, then the same
        # delete must now succeed (requirement #3)
        client.patch(
            f"/admin-management/users/{created_user.json()['user_id']}",
            json={"role_id": "admin", "is_active": True},
        )
        retry = client.delete(f"/admin-management/roles/{role_id}")

    assert retry.status_code == 204


def test_list_all_permissions_returns_the_real_fixed_set() -> None:
    with TestClient(app) as client:
        response = client.get("/admin-management/permissions")
    assert response.status_code == 200
    assert "universities:write" in response.json()
    assert "admin:manage_users" in response.json()


# ── a real second role genuinely restricts access (requirement #3) ──────


@pytest.mark.enforce_admin_auth
def test_a_restricted_role_cannot_reach_a_permission_it_lacks(cleanup_role, cleanup_user) -> None:
    """The real end-to-end proof this system is genuinely extensible, not
    hardcoded to one role: create a 'counsellor' role with ONLY
    records:read, create a real user under it, log in for real, confirm
    that user can read records but is genuinely 403'd on a
    universities:write action."""
    from app.core.admin_auth import hash_password

    role_id = f"counsellor-{uuid4().hex[:8]}"
    cleanup_role(role_id)
    email = f"counsellor-{uuid4().hex[:8]}@example.com"

    async def setup() -> None:
        engine = _fresh_engine()
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO admin_roles (role_id, display_name) VALUES (:r, 'Counsellor')"
                    ),
                    {"r": role_id},
                )
                await conn.execute(
                    text(
                        "INSERT INTO admin_role_permissions (role_id, permission_key) "
                        "VALUES (:r, 'records:read')"
                    ),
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
                cleanup_user(user_id)
        finally:
            await engine.dispose()

    asyncio.run(setup())

    with TestClient(app) as client:
        login = client.post(
            "/admin-auth/login", json={"email": email, "password": "a-real-password-123"}
        )
        assert login.status_code == 200
        token = login.json()["session_token"]

        allowed = client.get("/admin/records", headers={"X-Admin-Session": token})
        denied = client.post(
            "/universities",
            headers={"X-Admin-Session": token},
            json={"master_university_id": "uni-should-never-be-created", "university_name": "x"},
        )

    assert allowed.status_code == 200
    assert denied.status_code == 403
