"""Intakes page: route behaviour (services mocked) + the real SQL on Postgres."""

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import app
from app.services import intake_overview, intake_review, refresh_engine
from app.services.refresh_engine import NothingToRefreshError, RunAlreadyActiveError
from tests.conftest import ADMIN_AUTH_HEADERS


def test_refresh_period_starts_one_run_per_university_and_reports_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unis(
        engine: object, month: int | None, year: int, term: str | None = None
    ) -> list[tuple[str, str, int]]:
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
    assert seen[0]["month"] == 1 and seen[0]["year"] == 2027 and seen[0]["auto"] is True
    assert bad.status_code == 422


def test_refresh_period_with_no_intakes_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def none(
        engine: object, month: int | None, year: int, term: str | None = None
    ) -> list[tuple[str, str, int]]:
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


@pytest.mark.smoke
def test_hand_pasted_sources_are_never_picked_for_a_refresh() -> None:
    from uuid import uuid4

    from sqlalchemy import text

    from app.services import courses

    async def scenario() -> None:
        engine = create_async_engine(get_settings().database_url)
        uid = f"uni-manual-src-{uuid4().hex[:8]}"
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO university_metadata (master_university_id, university_name) "
                        "VALUES (:id, 'Manual Src')"
                    ),
                    {"id": uid},
                )
            course = await courses.create_course(
                engine, uid, courses.CourseCreate(course_name="MSc X", degree_level="Postgraduate")
            )
            async with engine.begin() as conn:
                for url in ("https://x.ac.uk/c/msc-x", "manual://text/abc123"):
                    await conn.execute(
                        text(
                            "INSERT INTO course_source "
                            "(course_id, url, normalized_url, role, state) "
                            "VALUES (:c, :u, :u, 'course_detail', 'ok')"
                        ),
                        {"c": course.id, "u": url},
                    )
                rows = (
                    await conn.execute(
                        refresh_engine._SOURCES_FOR_SCOPE,
                        {"uid": uid, "no_scope": True, "intake_ids": []},
                    )
                ).all()
            assert [r[0] for r in rows] == ["https://x.ac.uk/c/msc-x"]
        finally:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                    {"id": uid},
                )
            await engine.dispose()

    asyncio.run(scenario())


def test_review_endpoint_returns_what_to_check(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_review(
        engine: object, month: int | None, year: int, term: str | None = None
    ) -> list[Any]:
        return [
            intake_review.UniversityReview(
                master_university_id="u-a", university_name="Alpha", ready=2
            )
        ]

    monkeypatch.setattr(intake_review, "review", fake_review)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-intakes/review?month=5&year=2027")
    assert response.status_code == 200
    assert response.json()[0]["ready"] == 2


def test_review_notes_are_plain_sentences() -> None:
    notes = intake_review.intake_notes(
        {"fees": "x", "no_scholarship": True},
        {"fees": {"source": "combined"}},
        new_course=True,
        page_gone=True,
        issues=[{"field": "key_dates", "code": "number_not_on_page"}],
    )
    assert notes[0].startswith("The course page is no longer")
    assert any(n.startswith("Empty: Academic requirement") for n in notes)
    assert "Scholarships" not in next(n for n in notes if n.startswith("Empty:"))
    assert "Added from general pages, please check: Fees" in notes
    assert "Key dates left out: a number was not on the page" in notes


@pytest.mark.smoke
def test_review_queries_run_on_real_postgres() -> None:
    async def run() -> None:
        engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
        try:
            periods = await intake_overview.list_periods(engine)
            for p in periods[:1]:
                await intake_review.review(engine, p.month, p.year)
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_worker_status_shows_a_waiting_search_and_the_line_length() -> None:
    import redis as sync_redis

    key = "course_discovery:uni-worker-status-x"
    cleanup = sync_redis.Redis.from_url(get_settings().redis_url)
    cleanup.set(key, '{"status": "queued"}', ex=60)
    try:
        with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
            response = client.get("/course-intakes/worker")
        body = response.json()
        assert response.status_code == 200
        assert isinstance(body["jobs_in_line"], int) and isinstance(body["runs"], list)
        assert {"university_id": "uni-worker-status-x", "status": "queued"} in body["searches"]
    finally:
        cleanup.delete(key)


def test_refresh_period_accepts_a_term_and_passes_it_on(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    async def unis(
        engine: object, month: int | None, year: int, term: str | None = None
    ) -> list[tuple[str, str, int]]:
        seen.append({"month": month, "year": year, "term": term})
        return [("u-a", "Alpha", 3)]

    async def fake_create(engine: object, uid: str, **kw: Any) -> Any:
        seen.append(kw)
        return SimpleNs(id=7)

    monkeypatch.setattr(intake_overview, "universities_for_period", unis)
    monkeypatch.setattr(refresh_engine, "create_run", fake_create)
    monkeypatch.setattr("app.worker.run_course_refresh.delay", lambda rid: None)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        ok = client.post("/course-intakes/refresh", json={"term": "fall", "year": 2027})
        both = client.post(
            "/course-intakes/refresh", json={"month": 9, "term": "fall", "year": 2027}
        )
        neither = client.post("/course-intakes/refresh", json={"year": 2027})
    assert ok.status_code == 200
    assert seen[0] == {"month": None, "year": 2027, "term": "fall"}
    assert seen[1]["term"] == "fall" and seen[1]["month"] is None
    assert both.status_code == 422 and neither.status_code == 422
