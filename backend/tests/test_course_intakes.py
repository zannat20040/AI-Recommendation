"""Intakes page: route behaviour (services mocked) + the real SQL on Postgres."""

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import app
from app.services import intake_overview, refresh_engine
from app.services.refresh_engine import NothingToRefreshError, RunAlreadyActiveError
from tests.conftest import ADMIN_AUTH_HEADERS


def test_refresh_period_starts_one_run_per_university_and_reports_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unis(engine: object, month: int, year: int) -> list[tuple[str, str, int]]:
        return [("u-a", "Alpha", 3), ("u-b", "Beta", 1), ("u-c", "Gamma", 2)]

    outcomes: list[Any] = [
        SimpleNs(id=11),
        RunAlreadyActiveError(4),
        NothingToRefreshError("no source pages recorded"),
    ]
    seen: list[dict[str, Any]] = []

    async def fake_create(engine: object, uid: str, **kw: Any) -> Any:
        seen.append({"uid": uid, **kw})
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    sent: list[int] = []
    monkeypatch.setattr(intake_overview, "universities_for_period", unis)
    monkeypatch.setattr(refresh_engine, "create_run", fake_create)
    monkeypatch.setattr("app.worker.run_course_refresh.delay", lambda rid: sent.append(rid))
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        r = client.post("/course-intakes/refresh", json={"month": 1, "year": 2027})
        bad = client.post("/course-intakes/refresh", json={"month": 13, "year": 2027})
    assert r.status_code == 200
    assert [x["outcome"] for x in r.json()] == ["started", "already_running", "nothing_to_refresh"]
    assert sent == [11]
    assert seen[0]["month"] == 1 and seen[0]["year"] == 2027 and seen[0]["mode"] == "refresh"
    assert bad.status_code == 422


def test_refresh_period_with_no_intakes_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def none(engine: object, month: int, year: int) -> list[tuple[str, str, int]]:
        return []

    monkeypatch.setattr(intake_overview, "universities_for_period", none)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/course-intakes/refresh", json={"month": 5, "year": 2030})
    assert response.status_code == 404


class SimpleNs:
    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


@pytest.mark.smoke
def test_periods_and_status_queries_run_on_real_postgres() -> None:
    async def scenario() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            periods = await intake_overview.list_periods(engine)
            for p in periods:
                assert 1 <= p.month <= 12 and p.intakes >= p.courses >= 1
            if periods:
                first = periods[0]
                statuses = await intake_overview.period_status(engine, first.month, first.year)
                assert statuses and all(s.intakes >= 1 for s in statuses)
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_describe_page_says_plainly_what_happened() -> None:
    d = intake_overview.describe_page
    assert "not re-read" in d("done", {"unchanged": True}, None)
    changed = d("done", {"intakes_updated": 2, "fields_changed": 5}, None)
    assert "2 intake(s) updated, 5 field(s)" in changed
    assert "nothing new" in d("done", {"intakes_unchanged": 1}, None)
    assert "paste" in d("needs_paste", {}, "too_short")
