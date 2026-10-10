import pytest
from fastapi.testclient import TestClient

from app.api.routes import tasks as tasks_route
from app.main import app


class _FakeAsyncResult:
    def __init__(self, task_id: str, app: object) -> None:
        self.state = _STATE
        self.result = _RESULT
        self.info = _INFO


_STATE = "PENDING"
_RESULT: object = None
_INFO: object = None


def _set_fake_result(state: str, result: object = None, info: object = None) -> None:
    global _STATE, _RESULT, _INFO
    _STATE, _RESULT, _INFO = state, result, info


def test_get_task_status_maps_success_state(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fake_result("SUCCESS", result={"ok": True})
    monkeypatch.setattr(tasks_route, "AsyncResult", _FakeAsyncResult)

    with TestClient(app) as client:
        response = client.get("/tasks/task-1")

    body = response.json()
    assert body["status"] == "success"
    assert body["result"] == {"ok": True}
    assert body["progress"] is None


def test_get_task_status_maps_failure_state(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fake_result("FAILURE", result="boom")
    monkeypatch.setattr(tasks_route, "AsyncResult", _FakeAsyncResult)

    with TestClient(app) as client:
        response = client.get("/tasks/task-1")

    body = response.json()
    assert body["status"] == "failure"
    assert body["error"] == "boom"


def test_get_task_status_surfaces_progress_meta(monkeypatch: pytest.MonkeyPatch) -> None:
    """A task mid-run that called self.update_state(state="PROGRESS", ...)
    (e.g. run_embedding_migration_task) must surface that meta as `progress`,
    distinct from `result` (only ever set on a terminal success)."""
    _set_fake_result("PROGRESS", info={"stage": "university_chunks", "done": 320, "total": 1558})
    monkeypatch.setattr(tasks_route, "AsyncResult", _FakeAsyncResult)

    with TestClient(app) as client:
        response = client.get("/tasks/task-1")

    body = response.json()
    assert body["status"] == "running"
    assert body["result"] is None
    assert body["progress"] == {"stage": "university_chunks", "done": 320, "total": 1558}


def test_get_task_status_ignores_non_dict_progress_info(monkeypatch: pytest.MonkeyPatch) -> None:
    """A PROGRESS state's `info` is only ever treated as real progress meta
    when it's actually a dict -- defends against Celery's own convention of
    sometimes stashing an exception there instead."""
    _set_fake_result("PROGRESS", info=RuntimeError("not a progress dict"))
    monkeypatch.setattr(tasks_route, "AsyncResult", _FakeAsyncResult)

    with TestClient(app) as client:
        response = client.get("/tasks/task-1")

    assert response.json()["progress"] is None
