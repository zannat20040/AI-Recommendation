"""Smoke test of the one-click update on the real local DB: finds pages, reads course
and general pages, joins them, survives a dead worker. `pytest -m smoke`, self-cleaning."""

import asyncio
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import auto_update, course_discovery, courses, refresh_engine, scrape_lock
from app.services.general_info import GeneralExtraction, GeneralFact
from app.services.page_fetch import FetchResult, content_hash
from tests.test_course_extraction import PAGE
from tests.test_refresh_engine_smoke import FakeLLM

pytestmark = pytest.mark.smoke

COURSE = "https://bil.ac.uk/courses/msc-accounting-and-finance"
HOSTEL = "https://bil.ac.uk/accommodation"
HOSTEL_TEXT = "Halls are five minutes from campus. A room costs GBP 180 per week."


class Fetcher:
    def __init__(self) -> None:
        self.failures = 1  # the hostel page fails once, then loads

    async def fetch(self, url: str) -> FetchResult:
        if url == COURSE:
            return FetchResult(url=url, kind="ok", text=PAGE, content_hash=content_hash(PAGE))
        if self.failures:
            self.failures -= 1
            return FetchResult(url=url, kind="error", reason="timeout")
        # few course words: still read, because it is a general page
        return FetchResult(
            url=url,
            kind="thin",
            reason="no_course_signals",
            text=HOSTEL_TEXT,
            content_hash=content_hash(HOSTEL_TEXT),
        )

    async def fetch_bytes(self, url: str) -> tuple[int | None, bytes]:
        return None, b""


class Llm(FakeLLM):
    async def generate_structured(self, *, system: str, user: str, schema: Any) -> Any:
        if schema is GeneralExtraction:
            return GeneralExtraction(
                facts=[
                    GeneralFact(
                        field="university_accommodation",
                        text="A room costs GBP 180 per week.",
                        quote="A room costs GBP 180 per week",
                    )
                ]
            )
        return await super().generate_structured(system=system, user=user, schema=schema)


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    uid = f"uni-auto-smoke-{uuid4().hex[:8]}"
    enqueued: list[list[str]] = []

    async def yes(*a: Any, **k: Any) -> bool:
        return True

    async def nothing(*a: Any, **k: Any) -> None:
        return None

    async def fake_push(*args: Any, **kwargs: Any) -> Any:
        assert kwargs.get("enqueue") is False
        await courses.set_intake_pushed(engine, args[5], None)
        return SimpleNamespace(pdf_id=f"pdf-{args[5]}")

    async def fake_enqueue(redis: Any, university_id: str, pdf_ids: list[str]) -> Any:
        enqueued.append(pdf_ids)
        return "enqueued", "task-1"

    async def fake_discover(e: Any, fetcher: Any, llm: Any, university_id: str, base: str) -> Any:
        async with engine.begin() as conn:
            for url, category in ((COURSE, "course_detail"), (HOSTEL, "accommodation")):
                await conn.execute(
                    text(
                        "INSERT INTO discovered_url (master_university_id, url, normalized_url, "
                        "category) VALUES (:u, :url, :url, :c)"
                    ),
                    {"u": university_id, "url": url, "c": category},
                )
        return SimpleNamespace(new=2, gone=0, sitemap_found=True)

    monkeypatch.setattr(scrape_lock, "acquire", yes)
    monkeypatch.setattr(scrape_lock, "renew", yes)
    monkeypatch.setattr(scrape_lock, "release", nothing)
    monkeypatch.setattr(scrape_lock, "holder", nothing)
    monkeypatch.setattr(scrape_lock, "renew_locks_periodically", nothing)
    monkeypatch.setattr(auto_update.intake_push, "push_intake", fake_push)
    monkeypatch.setattr(auto_update.intake_push, "enqueue_scrape_many", fake_enqueue)
    monkeypatch.setattr(course_discovery, "discover", fake_discover)
    settings, redis = get_settings(), object()
    llm = Llm()
    llm.fail_with_quota = False
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata (master_university_id, university_name, "
                    "official_website) VALUES (:id, 'Auto Smoke', 'https://bil.ac.uk')"
                ),
                {"id": uid},
            )
        run = await refresh_engine.create_run(engine, uid, mode="ingest", auto=True)
        assert run.counts == {}

        # a worker that died: the run says "running" and nobody holds its lock
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE refresh_run SET status = 'running' WHERE id = :id"), {"id": run.id}
            )
        assert run.id in await refresh_engine.resume_interrupted(engine, redis)

        done = await refresh_engine.run_refresh(engine, settings, redis, Fetcher(), llm, run.id)
        assert done.status == "completed", done
        assert done.counts == {"done": 2}  # the failed page was tried again
        assert done.result["course_pages"] == 1 and done.result["general_pages"] == 1
        assert done.result["intakes_joined"] == 1 and len(enqueued) == 1

        (course,) = (await courses.list_courses(engine, uid)).items
        (intake,) = await courses.list_intakes(engine, uid, course.id)
        assert intake.data.university_accommodation == "A room costs GBP 180 per week."
        assert intake.field_provenance["university_accommodation"]["urls"] == [HOSTEL]
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": uid},
            )
        await engine.dispose()


def test_one_click_update_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_scenario(monkeypatch))
