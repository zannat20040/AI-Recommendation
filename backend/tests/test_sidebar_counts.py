from fastapi.testclient import TestClient

from app.core.admin_auth import AdminUser, get_current_admin_user
from app.main import app
from tests.conftest import ADMIN_AUTH_HEADERS


def test_sidebar_counts_match_the_lists_the_badges_used_to_count() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        counts = client.get("/admin/sidebar-counts").json()
        universities = client.get("/universities").json()
        records = client.get("/admin/records").json()
        leads = client.get("/admin/leads").json()
        users = client.get("/admin-management/users").json()
        roles = client.get("/admin-management/roles").json()
        alumni = client.get("/alumni/count").json()
        picker = client.get("/course-entries").json()

    assert counts == {
        "universities": len(universities),
        "alumni": alumni["total"],
        "records": len(records),
        "leads": len(leads),
        "roles": len(roles),
        "users": len(users),
        "course_entries": sum(u["course_entry_count"] for u in picker),
    }


def test_sidebar_counts_gives_nothing_to_a_role_without_permissions() -> None:
    async def _user_without_permissions() -> AdminUser:
        return AdminUser(
            user_id="no-perms", email="test@example.com", role_id="no-such-role", is_active=True
        )

    previous = app.dependency_overrides.get(get_current_admin_user)
    app.dependency_overrides[get_current_admin_user] = _user_without_permissions
    try:
        with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
            response = client.get("/admin/sidebar-counts")
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_current_admin_user, None)
        else:
            app.dependency_overrides[get_current_admin_user] = previous

    assert response.status_code == 200
    assert all(value is None for value in response.json().values())
