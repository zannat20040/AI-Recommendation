"""Route tests for discovery + refresh runs (services/Celery mocked).
Real-Postgres engine behaviour: tests/test_refresh_engine_smoke.py."""

from types import SimpleNamespace
from typing import Any

import pytest
import redis as sync_redis
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app
from app.services import course_discovery, refresh_engine
from app.services.refresh_engine import Run, RunItem
from tests.conftest import ADMIN_AUTH_HEADERS

BASE = "/universities/uni-route-x/course-sources"


def _run(**over: Any) -> Run:
    values: dict[str, Any] = dict(
        id=7,
        master_university_id="uni-route-x",
        status="queued",
        pause_reason=None,
        mode="refresh",
        scope={},
        result={},
        created_by="u1",
        created_at="2026-12-05T10:00:00",
        started_at=None,
        finished_at=None,
        counts={"pending": 2},
    )
    values.update(over)
    return Run(**values)


def _item(**over: Any) -> RunItem:
    values: dict[str, Any] = dict(
        id=3,
        run_id=7,
        url="https://x.ac.uk/c",
        position=0,
        state="needs_paste",
        error_class="thin",
        error_detail="too_short",
        attempts=1,
        result={},
    )
    values.update(over)
    return RunItem(**values)


@pytest.fixture
def university_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    async def exists(engine: object, uid: str) -> bool:
        return True

    monkeypatch.setattr("app.services.universities.university_exists", exists)


def test_start_discovery_enqueues_then_blocks_a_second_run(
    monkeypatch: pytest.MonkeyPatch, university_exists: None
) -> None:
    async def resolve(engine: object, uid: str, base: str | None) -> str:
        return "https://x.ac.uk"

    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(course_discovery, "resolve_base_url", resolve)
    monkeypatch.setattr(
        "app.worker.discover_university_courses.delay",
        lambda *a: sent.append(a) or SimpleNamespace(id="t-1"),
    )
    cleanup = sync_redis.Redis.from_url(get_settings().redis_url)
    cleanup.delete("course_discovery:uni-route-x")
    try:
        with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
            first = client.post(f"{BASE}/discovery", json={})
            second = client.post(f"{BASE}/discovery", json={})
            status = client.get(f"{BASE}/discovery")
        assert first.status_code == 202 and first.json() == {"task_id": "t-1"}
        assert second.status_code == 409 and len(sent) == 1
        assert status.json() == {"status": "queued"}
    finally:
        cleanup.delete("course_discovery:uni-route-x")


def test_a_discovery_status_stuck_on_running_can_be_restarted(
    monkeypatch: pytest.MonkeyPatch, university_exists: None
) -> None:
    async def resolve(engine: object, uid: str, base: str | None) -> str:
        return "https://x.ac.uk"

    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(course_discovery, "resolve_base_url", resolve)
    monkeypatch.setattr(
        "app.worker.discover_university_courses.delay",
        lambda *a: sent.append(a) or SimpleNamespace(id="t-2"),
    )
    key = "course_discovery:uni-route-x"
    cleanup = sync_redis.Redis.from_url(get_settings().redis_url)
    try:
        # said "running" for 20 minutes: its task died
        cleanup.set(key, '{"status": "running"}', ex=3600 - 20 * 60)
        with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
            seen = client.get(f"{BASE}/discovery").json()
            restarted = client.post(f"{BASE}/discovery", json={})
        assert seen["status"] == "failed" and seen["error_class"] == "stalled"
        assert restarted.status_code == 202 and len(sent) == 1
    finally:
        cleanup.delete(key)


def test_start_discovery_without_any_website_is_422(
    monkeypatch: pytest.MonkeyPatch, university_exists: None
) -> None:
    async def resolve(engine: object, uid: str, base: str | None) -> str:
        raise course_discovery.NoBaseUrlError(uid)

    monkeypatch.setattr(course_discovery, "resolve_base_url", resolve)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.post(f"{BASE}/discovery", json={}).status_code == 422


def test_list_and_change_discovered_state(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake_list(engine: object, uid: str, **kw: Any) -> course_discovery.DiscoveredUrlPage:
        seen.update(kw)
        return course_discovery.DiscoveredUrlPage(items=[], total=0, limit=100, offset=0)

    async def fake_set(engine: object, uid: str, ids: list[int], state: str) -> int:
        seen["set"] = (ids, state)
        return len(ids)

    monkeypatch.setattr(course_discovery, "list_discovered", fake_list)
    monkeypatch.setattr(course_discovery, "set_state", fake_set)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        listed = client.get(f"{BASE}/discovered?state=new&category=course_detail")
        changed = client.post(f"{BASE}/discovered/state", json={"ids": [1, 2], "state": "accepted"})
        bad = client.post(f"{BASE}/discovered/state", json={"ids": [1], "state": "gone"})
    assert listed.status_code == 200 and seen["state"] == "new"
    assert changed.json() == {"changed": 2} and seen["set"] == ([1, 2], "accepted")
    assert bad.status_code == 422


def test_create_run_enqueues_and_maps_errors(
    monkeypatch: pytest.MonkeyPatch, university_exists: None
) -> None:
    outcomes: list[Any] = [
        _run(),
        refresh_engine.RunAlreadyActiveError(4),
        refresh_engine.NothingToRefreshError("no pages"),
    ]

    async def fake_create(engine: object, uid: str, **kw: Any) -> Run:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    sent: list[int] = []
    monkeypatch.setattr(refresh_engine, "create_run", fake_create)
    monkeypatch.setattr("app.worker.run_course_refresh.delay", lambda rid: sent.append(rid))
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        ok = client.post(f"{BASE}/runs", json={"mode": "refresh", "month": 10, "year": 2027})
        busy = client.post(f"{BASE}/runs", json={})
        empty = client.post(f"{BASE}/runs", json={})
        half = client.post(f"{BASE}/runs", json={"month": 10})
    assert ok.status_code == 202 and sent == [7]
    assert busy.status_code == 409 and empty.status_code == 422 and half.status_code == 422


def test_get_run_items_resume_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    async def get_run(engine: object, uid: str, run_id: int) -> Run:
        if run_id == 404:
            raise refresh_engine.RunNotFoundError(run_id)
        return _run(status="paused")

    async def list_items(engine: object, run_id: int, **kw: Any) -> list[RunItem]:
        return [_item()]

    async def resume(engine: object, uid: str, run_id: int, *, retry_skipped: bool) -> Run:
        return _run(status="queued", counts={"pending": 1 + int(retry_skipped)})

    async def cancel(engine: object, uid: str, run_id: int) -> Run:
        raise refresh_engine.RunStateError("run is completed, not active")

    sent: list[int] = []
    monkeypatch.setattr(refresh_engine, "get_university_run", get_run)
    monkeypatch.setattr(refresh_engine, "list_items", list_items)
    monkeypatch.setattr(refresh_engine, "prepare_resume", resume)
    monkeypatch.setattr(refresh_engine, "cancel_run", cancel)
    monkeypatch.setattr("app.worker.run_course_refresh.delay", lambda rid: sent.append(rid))
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.get(f"{BASE}/runs/7").json()["status"] == "paused"
        assert client.get(f"{BASE}/runs/404").status_code == 404
        items = client.get(f"{BASE}/runs/7/items?state=needs_paste")
        resumed = client.post(f"{BASE}/runs/7/resume", json={"retry_skipped": True})
        cancelled = client.post(f"{BASE}/runs/7/cancel")
    assert items.json()[0]["state"] == "needs_paste"
    assert resumed.status_code == 200 and resumed.json()["counts"] == {"pending": 2}
    assert sent == [7] and cancelled.status_code == 409


def test_latest_run_may_be_null(monkeypatch: pytest.MonkeyPatch) -> None:
    async def none(engine: object, uid: str) -> None:
        return None

    monkeypatch.setattr(refresh_engine, "latest_run", none)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get(f"{BASE}/runs/latest")
    assert response.status_code == 200 and response.json() is None


def test_paste_validates_length_and_maps_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.llm import LLMRateLimitError

    outcomes: list[Any] = [
        _item(state="done"),
        refresh_engine.RunStateError("x"),
        LLMRateLimitError("q"),
    ]

    async def fake_paste(*args: Any, **kw: Any) -> RunItem:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(refresh_engine, "paste_item", fake_paste)
    monkeypatch.setattr("app.api.routes.course_refresh.get_structured_llm", lambda s: object())
    body = {"text": "page text " * 40}
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        short = client.post(f"{BASE}/runs/7/items/3/paste", json={"text": "tiny"})
        ok = client.post(f"{BASE}/runs/7/items/3/paste", json=body)
        wrong_state = client.post(f"{BASE}/runs/7/items/3/paste", json=body)
        quota = client.post(f"{BASE}/runs/7/items/3/paste", json=body)
    assert short.status_code == 422
    assert ok.json()["state"] == "done"
    assert wrong_state.status_code == 409 and quota.status_code == 503


def test_official_website_is_saved_apart_from_the_whitelist(
    monkeypatch: pytest.MonkeyPatch, university_exists: None
) -> None:
    saved: list[str | None] = []

    async def fake_set(engine: object, uid: str, url: str | None) -> None:
        saved.append(url)

    monkeypatch.setattr(course_discovery, "set_official_website", fake_set)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        ok = client.put(f"{BASE}/website", json={"url": " https://bil.ac.uk "})
        bad = client.put(f"{BASE}/website", json={"url": "bil.ac.uk"})
    assert ok.status_code == 200 and ok.json() == {"url": "https://bil.ac.uk"}
    assert bad.status_code == 422
    assert saved == ["https://bil.ac.uk"]


def test_create_run_passes_a_single_page_url_and_rejects_junk(
    monkeypatch: pytest.MonkeyPatch, university_exists: None
) -> None:
    seen: dict[str, Any] = {}

    async def fake_create(engine: object, uid: str, **kw: Any) -> Run:
        seen.update(kw)
        return _run()

    monkeypatch.setattr(refresh_engine, "create_run", fake_create)
    monkeypatch.setattr("app.worker.run_course_refresh.delay", lambda rid: None)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        ok = client.post(f"{BASE}/runs", json={"mode": "ingest", "page_url": "https://x.ac.uk/c/a"})
        bad = client.post(f"{BASE}/runs", json={"mode": "ingest", "page_url": "not a link"})
    assert ok.status_code == 202 and seen["page_url"] == "https://x.ac.uk/c/a"
    assert bad.status_code == 422


def test_daily_quota_pause_reason_and_resume_wait() -> None:
    from datetime import UTC, datetime, timedelta

    from app.services import refresh_engine as re_
    from app.services.llm import LLMDailyQuotaError, LLMRateLimitError

    reason = re_._quota_pause_reason(LLMDailyQuotaError("x"))
    assert reason.startswith("PAUSED_QUOTA_EXCEEDED")
    assert re_._still_waiting_for_quota_reset("paused", reason)  # before the reset: leave it
    assert not re_._still_waiting_for_quota_reset("running", reason)
    past = (datetime.now(UTC) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%MZ")
    assert not re_._still_waiting_for_quota_reset("paused", f"PAUSED_QUOTA_EXCEEDED: until {past}")
    # an ordinary busy-minute 429 keeps the 5-minute auto-resume
    ordinary = re_._quota_pause_reason(LLMRateLimitError("429"))
    assert ordinary.startswith("AI quota:")
    assert not re_._still_waiting_for_quota_reset("paused", ordinary)
