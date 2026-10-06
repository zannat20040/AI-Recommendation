"""Route tests for the autonomous pipeline agent's trigger/list/detail
endpoints -- services and the Celery enqueue mocked, same convention as
test_universities.py's scrape/cutover enqueue tests."""

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import pipeline_agent_log
from tests.conftest import ADMIN_AUTH_HEADERS


def test_trigger_404s_on_unknown_university(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return False

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/pipeline-agent/run", json={"university_ids": ["uni-missing"]})

    assert response.status_code == 404


def test_trigger_enqueues_task_and_returns_202(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    enqueued: dict[str, object] = {}

    def fake_apply_async(args: list, task_id: str) -> SimpleNamespace:
        enqueued["args"] = args
        enqueued["task_id"] = task_id
        return SimpleNamespace(id=task_id)

    logged: dict[str, object] = {}

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr(
        "app.api.routes.pipeline_agent.run_pipeline_agent_task.apply_async", fake_apply_async
    )
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/pipeline-agent/run", json={"university_ids": ["uni-a", "uni-b"]})

    assert response.status_code == 202
    body = response.json()
    assert body["task_id"] == enqueued["task_id"]
    run_id, target_ids, requested_by = enqueued["args"]
    assert run_id == body["run_id"]
    assert target_ids == ["uni-a", "uni-b"]
    assert logged["action"] == "pipeline_agent_run_started"
    assert logged["entity_id"] == body["run_id"]


def test_trigger_requires_at_least_one_university() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/pipeline-agent/run", json={"university_ids": []})
    assert response.status_code == 422


def test_list_runs_returns_summaries(monkeypatch: pytest.MonkeyPatch) -> None:
    summary = pipeline_agent_log.RunSummary(
        run_id="pa-1",
        celery_task_id="task-1",
        requested_by="usr-test-fixture01",
        target_university_ids=["uni-a"],
        status="done",
        error=None,
        started_at=datetime(2026, 10, 4, 10, 0),
        finished_at=datetime(2026, 10, 4, 10, 5),
    )

    async def fake_list_runs(engine: object, limit: int = 50) -> list:
        return [summary]

    monkeypatch.setattr("app.services.pipeline_agent_log.list_runs", fake_list_runs)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/pipeline-agent/runs")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["run_id"] == "pa-1"


def test_get_run_404s_when_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_run_detail(engine: object, run_id: str):
        raise pipeline_agent_log.RunNotFoundError(run_id)

    monkeypatch.setattr("app.services.pipeline_agent_log.get_run_detail", fake_get_run_detail)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/pipeline-agent/runs/pa-missing")

    assert response.status_code == 404


def test_get_run_returns_full_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    detail = pipeline_agent_log.RunDetail(
        run_id="pa-1",
        celery_task_id="task-1",
        requested_by="usr-test-fixture01",
        target_university_ids=["uni-a"],
        status="done",
        error=None,
        started_at=datetime(2026, 10, 4, 10, 0),
        finished_at=datetime(2026, 10, 4, 10, 5),
        universities=[
            pipeline_agent_log.UniversityRunEntry(
                master_university_id="uni-a",
                status="done",
                summary={"touched": 2, "cutover_applied": True, "cleaned_up": 0},
                error=None,
                started_at=datetime(2026, 10, 4, 10, 0),
                finished_at=datetime(2026, 10, 4, 10, 5),
            )
        ],
        stage_log=[
            pipeline_agent_log.StageLogEntry(
                id=1,
                master_university_id="uni-a",
                stage="cutover",
                outcome="ok",
                detail={},
                created_at=datetime(2026, 10, 4, 10, 4),
            )
        ],
        field_research_log=[],
    )

    async def fake_get_run_detail(engine: object, run_id: str):
        assert run_id == "pa-1"
        return detail

    monkeypatch.setattr("app.services.pipeline_agent_log.get_run_detail", fake_get_run_detail)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/pipeline-agent/runs/pa-1")

    assert response.status_code == 200
    body = response.json()
    assert body["universities"][0]["summary"]["cutover_applied"] is True
    assert body["stage_log"][0]["stage"] == "cutover"
