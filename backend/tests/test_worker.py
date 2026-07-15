"""task_is_alive: stale-lock detection must never call a live task dead."""

from types import SimpleNamespace

import pytest

from app import worker


def _patch_celery(
    monkeypatch: pytest.MonkeyPatch,
    *,
    state: str,
    active: dict | None = None,
    reserved: dict | None = None,
) -> None:
    class _FakeResult:
        def __init__(self, task_id: str, app: object = None) -> None:
            self.state = state

    monkeypatch.setattr("app.worker.AsyncResult", _FakeResult)
    fake_inspect = SimpleNamespace(active=lambda: active, reserved=lambda: reserved)
    monkeypatch.setattr(worker.celery_app.control, "inspect", lambda timeout=None: fake_inspect)


def test_finished_task_is_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_celery(monkeypatch, state="SUCCESS")
    assert worker.task_is_alive("task-x") is False


def test_started_task_on_a_worker_is_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_celery(monkeypatch, state="STARTED", active={"w1": [{"id": "task-x"}]})
    assert worker.task_is_alive("task-x") is True


def test_reserved_task_is_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_celery(monkeypatch, state="STARTED", reserved={"w1": [{"id": "task-x"}]})
    assert worker.task_is_alive("task-x") is True


def test_started_task_on_no_worker_is_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    # the crash scenario: STARTED recorded durably, then the worker was killed
    _patch_celery(monkeypatch, state="STARTED", active={"w1": [{"id": "other-task"}]})
    assert worker.task_is_alive("task-x") is False


def test_started_task_with_no_workers_online_is_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_celery(monkeypatch, state="STARTED", active=None, reserved=None)
    assert worker.task_is_alive("task-x") is False


def test_pending_task_counts_as_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    # PENDING may mean "still queued, waiting for a worker" — never steal its lock
    _patch_celery(monkeypatch, state="PENDING", active=None, reserved=None)
    assert worker.task_is_alive("task-x") is True
