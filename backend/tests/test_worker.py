"""task_is_alive: stale-lock detection must never call a live task dead."""

import asyncio
from types import SimpleNamespace

import pytest

from app import worker
from app.services.embedding_migration import EmbeddingMigrationReport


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


def test_started_task_absent_from_a_replying_worker_is_dead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the crash scenario: STARTED recorded durably, then the worker was killed;
    # the restarted (idle) worker replies and does not have the task
    _patch_celery(monkeypatch, state="STARTED", active={"w1": [{"id": "other-task"}]})
    assert worker.task_is_alive("task-x") is False


def test_started_task_with_idle_worker_replying_empty_is_dead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_celery(monkeypatch, state="STARTED", active={"w1": []}, reserved=None)
    assert worker.task_is_alive("task-x") is False


def test_no_inspect_replies_is_inconclusive_and_assumed_alive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a busy solo-pool worker cannot answer inspect while running a task:
    # silence must never justify stealing a possibly-running task's lock
    _patch_celery(monkeypatch, state="STARTED", active=None, reserved=None)
    assert worker.task_is_alive("task-x") is True


def test_pending_task_counts_as_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    # PENDING may mean "still queued, waiting for a worker" — never steal its lock
    _patch_celery(monkeypatch, state="PENDING", active=None, reserved=None)
    assert worker.task_is_alive("task-x") is True


def test_embedding_migration_alarm_handler_raises_hard_timeout() -> None:
    """Real incident (2026-10): a wedged embedding-migration run occupied
    this project's single (--pool=solo) worker for 2+ hours with no error,
    blocking every task enqueued after it. run_embedding_migration_task
    wraps itself in a hard SIGALRM deadline so the worker can never be
    stuck forever again; this just confirms the handler itself raises the
    right, catchable exception type (the real signal.alarm/SIGALRM wiring
    is Unix-only and gated by a hasattr check, never exercised on this
    Windows dev machine's test run)."""
    with pytest.raises(worker.EmbeddingMigrationHardTimeoutError):
        worker._embedding_migration_alarm_handler(0, None)


class _FakeRedis:
    @classmethod
    def from_url(cls, url: str) -> "_FakeRedis":
        return cls()

    async def delete(self, key: str) -> None:
        pass

    async def aclose(self) -> None:
        pass


class _FakeEngine:
    async def dispose(self) -> None:
        pass


def _patch_fresh_engine_and_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "create_async_engine", lambda *a, **kw: _FakeEngine())
    monkeypatch.setattr(worker.Redis, "from_url", _FakeRedis.from_url)


def test_embedding_migration_activity_log_includes_first_real_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real gap found live (2026-10): the Activity log only ever showed an
    error COUNT ("671 batch error(s)"), never the actual exception text --
    with no way to see WHY batches were failing, every fix attempt was a
    guess. The finished-run log entry must include the first real error
    message, not just how many there were."""
    _patch_fresh_engine_and_redis(monkeypatch)
    report = EmbeddingMigrationReport(
        university_chunks_total=10,
        university_chunks_migrated=8,
        university_chunks_skipped=0,
        alumni_total=0,
        alumni_migrated=0,
        alumni_skipped=0,
        approved_corpus_total=0,
        approved_corpus_migrated=0,
        approved_corpus_skipped=0,
        errors=["university_chunks batch 0: TimeoutError: deadline exceeded", "another one"],
    )

    async def fake_run_embedding_migration(
        engine: object, settings: object, **kw: object
    ) -> object:
        return report

    monkeypatch.setattr(
        worker.embedding_migration, "run_embedding_migration", fake_run_embedding_migration
    )

    logged: dict[str, object] = {}

    async def fake_log_action(engine: object, user_id: str, action: str, **kw: object) -> None:
        logged["action"] = action
        logged["detail"] = kw.get("detail")

    monkeypatch.setattr(worker.activity, "log_action", fake_log_action)

    asyncio.run(
        worker._run_embedding_migration_with_fresh_engine(
            SimpleNamespace(update_state=lambda **kw: None), "usr-1", False
        )
    )

    assert logged["action"] == "embedding_migration_finished"
    assert (
        "first error: university_chunks batch 0: TimeoutError: deadline exceeded"
        in logged["detail"]
    )


def test_embedding_migration_activity_log_omits_error_sample_when_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_fresh_engine_and_redis(monkeypatch)
    report = EmbeddingMigrationReport(
        university_chunks_total=10,
        university_chunks_migrated=10,
        university_chunks_skipped=0,
        alumni_total=0,
        alumni_migrated=0,
        alumni_skipped=0,
        approved_corpus_total=0,
        approved_corpus_migrated=0,
        approved_corpus_skipped=0,
        errors=[],
    )

    async def fake_run_embedding_migration(
        engine: object, settings: object, **kw: object
    ) -> object:
        return report

    monkeypatch.setattr(
        worker.embedding_migration, "run_embedding_migration", fake_run_embedding_migration
    )

    logged: dict[str, object] = {}

    async def fake_log_action(engine: object, user_id: str, action: str, **kw: object) -> None:
        logged["detail"] = kw.get("detail")

    monkeypatch.setattr(worker.activity, "log_action", fake_log_action)

    asyncio.run(
        worker._run_embedding_migration_with_fresh_engine(
            SimpleNamespace(update_state=lambda **kw: None), "usr-1", False
        )
    )

    assert "first error" not in logged["detail"]
