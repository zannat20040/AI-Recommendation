"""Routes of "Delete old data": the typed-name guard, locking, enqueue and auth."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import old_data
from tests.conftest import ADMIN_AUTH_HEADERS


def _patch(monkeypatch: pytest.MonkeyPatch, name: str | None) -> list[Any]:
    enqueued: list[Any] = []

    async def fake_name(engine: object, university_id: str) -> str | None:
        return name

    async def no_op(*args: object, **kwargs: object) -> None:
        return None

    class _Task:
        def apply_async(self, args: list[Any], task_id: str) -> None:
            enqueued.append(args)

    monkeypatch.setattr("app.services.universities.get_university_name", fake_name)
    monkeypatch.setattr("app.api.routes.old_data._acquire_both_locks_or_409", no_op)
    monkeypatch.setattr("app.api.routes.old_data.delete_old_data_task", _Task())
    monkeypatch.setattr("app.services.activity.log_action", no_op)
    return enqueued


def _post(body: dict[str, Any]) -> Any:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        return client.post("/universities/uni-test/old-data/delete", json=body)


def test_matching_name_enqueues_without_requirements_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enqueued = _patch(monkeypatch, "Test University")
    response = _post({"confirm_name": " Test University "})
    assert response.status_code == 202 and response.json()["task_id"]
    assert enqueued == [["uni-test", False]]


def test_requirements_are_cleared_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    enqueued = _patch(monkeypatch, "Test University")
    _post({"confirm_name": "Test University", "include_requirements": True})
    assert enqueued == [["uni-test", True]]


def test_wrong_name_deletes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    enqueued = _patch(monkeypatch, "Test University")
    assert _post({"confirm_name": "test university"}).status_code == 422
    assert enqueued == []


def test_unknown_university_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    enqueued = _patch(monkeypatch, None)
    assert _post({"confirm_name": "x"}).status_code == 404
    assert enqueued == []


def test_preview_returns_the_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = old_data.OldDataPreview(
        links=1,
        pdfs=2,
        live_chunks=3,
        other_chunks=4,
        course_entries=5,
        requirement_values=6,
        new_live_chunks=7,
        new_staged_chunks=8,
    )

    async def fake_preview(engine: object, university_id: str) -> old_data.OldDataPreview:
        return counts

    monkeypatch.setattr("app.services.old_data.preview", fake_preview)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-test/old-data")
    assert response.status_code == 200 and response.json() == counts.model_dump()


@pytest.mark.enforce_admin_auth
def test_delete_requires_login() -> None:
    with TestClient(app) as client:
        response = client.post("/universities/uni-test/old-data/delete", json={"confirm_name": "x"})
    assert response.status_code == 401
