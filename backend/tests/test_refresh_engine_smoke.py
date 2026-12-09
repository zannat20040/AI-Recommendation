"""Smoke test: durable ingest/refresh runs against the real BLANK local DB.

Excluded from the default run; `pytest -m smoke` with DATABASE_URL pointing at
ai_recom_blank. Self-cleaning (own university, cascade delete). Fetcher, LLM,
PDF push and scrape enqueue are fakes; everything else is the real engine+SQL.
"""

import asyncio
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import course_discovery, courses, refresh_engine, scrape_lock
from app.services.course_extraction import (
    Evidence,
    ExtractedCourse,
    ExtractedIntake,
    PageExtraction,
)
from app.services.llm import LLMRateLimitError
from app.services.metadata_delta import ExtractedUniversityMetadata
from app.services.page_fetch import FetchResult, content_hash
from tests.test_course_extraction import PAGE

pytestmark = pytest.mark.smoke

URL_OK = "https://bil.ac.uk/courses/msc-accounting-and-finance"
URL_THIN = "https://bil.ac.uk/courses/msc-thin"
URL_GONE = "https://bil.ac.uk/courses/msc-removed"


class FakeFetcher:
    def __init__(self) -> None:
        self.pages = {
            URL_OK: FetchResult(url=URL_OK, kind="ok", text=PAGE, content_hash=content_hash(PAGE)),
            URL_THIN: FetchResult(url=URL_THIN, kind="thin", reason="too_short"),
            URL_GONE: FetchResult(url=URL_GONE, kind="gone", status_code=404, reason="http_404"),
        }

    async def fetch(self, url: str) -> FetchResult:
        return self.pages[url]

    async def fetch_bytes(self, url: str) -> tuple[int | None, bytes]:
        return None, b""


class FakeLLM:
    def __init__(self) -> None:
        self.fail_with_quota = True
        self.calls = 0
        self.rollup_calls = 0

    model = "fake"

    async def generate_structured(self, *, system: str, user: str, schema: Any) -> Any:
        if schema is ExtractedUniversityMetadata:  # the per-page requirements rollup
            self.rollup_calls += 1
            return ExtractedUniversityMetadata(min_ielts_required=6.0, moi_allowed=True)
        self.calls += 1
        if self.fail_with_quota:
            raise LLMRateLimitError("quota exhausted")
        return PageExtraction(
            is_course_page=True,
            courses=[
                ExtractedCourse(
                    course_name="MSc Accounting and Finance",
                    degree_level="MSc",
                    campus="London",
                    study_mode="Full-time",
                    duration="1 year",
                    intakes=[
                        ExtractedIntake(
                            intake_month=10,
                            intake_year=2027,
                            english_requirement="IELTS 6.0 with at least 5.5 in each skill.",
                            evidence=[
                                Evidence(
                                    field="english_requirement",
                                    quote="you'll need IELTS 6.0 (at least 5.5 in each skill)",
                                )
                            ],
                        )
                    ],
                )
            ],
        )


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    uid = f"uni-refresh-smoke-{uuid4().hex[:8]}"
    enqueued: list[list[str]] = []

    async def acquire(*a: Any, **k: Any) -> bool:
        return True

    async def noop(*a: Any, **k: Any) -> None:
        return None

    async def renew(*a: Any, **k: Any) -> bool:
        return True

    async def fake_push(*args: Any, **kwargs: Any) -> Any:
        assert kwargs.get("enqueue") is False  # a run never enqueues per intake
        return SimpleNamespace(pdf_id=f"pdf-{args[5]}")

    async def fake_enqueue(redis: Any, university_id: str, pdf_ids: list[str]) -> Any:
        enqueued.append(pdf_ids)
        return "enqueued", "task-1"

    monkeypatch.setattr(scrape_lock, "acquire", acquire)
    monkeypatch.setattr(scrape_lock, "renew", renew)
    monkeypatch.setattr(scrape_lock, "release", noop)
    monkeypatch.setattr(refresh_engine.intake_push, "push_intake", fake_push)
    monkeypatch.setattr(refresh_engine.intake_push, "enqueue_scrape_many", fake_enqueue)
    settings, redis = get_settings(), object()
    fetcher, llm = FakeFetcher(), FakeLLM()
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata (master_university_id, university_name) "
                    "VALUES (:id, 'Refresh Smoke')"
                ),
                {"id": uid},
            )
            for url in (URL_OK, URL_THIN, URL_GONE):
                await conn.execute(
                    text(
                        "INSERT INTO discovered_url (master_university_id, url, normalized_url, "
                        "category, state) VALUES (:u, :url, :url, 'course_detail', 'accepted')"
                    ),
                    {"u": uid, "url": url},
                )

        # nothing accepted + no sources -> refuse; accepted pages -> ingest run
        run = await refresh_engine.create_run(engine, uid, mode="ingest")
        assert run.counts == {"pending": 3}
        with pytest.raises(refresh_engine.RunAlreadyActiveError):
            await refresh_engine.create_run(engine, uid, mode="ingest")

        # AI quota out on the first item: run pauses, item stays pending, nothing lost
        paused = await refresh_engine.run_refresh(engine, settings, redis, fetcher, llm, run.id)
        assert paused.status == "paused" and "quota" in (paused.pause_reason or "")
        assert paused.counts == {"pending": 3}

        # quota back: resume finishes; thin -> needs_paste, 404 -> skipped, rest done
        llm.fail_with_quota = False
        await refresh_engine.prepare_resume(engine, uid, run.id)

        # a zero-length slice hands the worker back at once: queued, nothing processed
        sliced = await refresh_engine.run_refresh(
            engine, settings, redis, fetcher, llm, run.id, slice_seconds=0
        )
        assert (
            sliced.status == "queued" and sliced.pause_reason == refresh_engine.SLICE_PAUSE_REASON
        )
        assert sliced.counts == {"pending": 3}

        done = await refresh_engine.run_refresh(engine, settings, redis, fetcher, llm, run.id)
        assert done.status == "completed_with_errors"
        assert done.counts == {"done": 1, "needs_paste": 1, "skipped": 1}
        assert enqueued == [done.result["pdf_ids"]] and len(enqueued[0]) == 1  # ONE scrape
        items = {i.url: i for i in await refresh_engine.list_items(engine, run.id)}
        assert items[URL_THIN].state == "needs_paste"
        assert items[URL_GONE].state == "skipped" and items[URL_GONE].error_class == "gone"
        page = await courses.list_courses(engine, uid)
        assert page.total == 1 and page.items[0].ai_created
        intakes = await courses.list_intakes(engine, uid, page.items[0].id)
        assert [i.label for i in intakes] == ["October 2027"]
        assert "IELTS 6.0" in (intakes[0].data.english_requirement or "")

        # admin pastes the thin page's text: same pipeline, item resolves
        pasted = await refresh_engine.paste_item(
            engine, settings, redis, llm, uid, run.id, items[URL_THIN].id, PAGE
        )
        assert pasted.state == "done"
        with pytest.raises(refresh_engine.RunStateError):
            await refresh_engine.paste_item(
                engine, settings, redis, llm, uid, run.id, items[URL_OK].id, PAGE
            )

        # facts found on the pages wait for review; no live field is touched
        async with engine.connect() as conn:
            meta = (
                await conn.execute(
                    text(
                        "SELECT min_ielts_required, moi_allowed FROM university_metadata "
                        "WHERE master_university_id = :id"
                    ),
                    {"id": uid},
                )
            ).one()
            waiting = {
                r[0]
                for r in await conn.execute(
                    text(
                        "SELECT field_name FROM university_metadata_staging WHERE "
                        "master_university_id = :id AND applied_at IS NULL "
                        "AND superseded_at IS NULL"
                    ),
                    {"id": uid},
                )
            }
        assert meta.min_ielts_required is None and meta.moi_allowed is None
        assert {"min_ielts_required", "moi_allowed"} <= waiting

        # checking the same pages again: unchanged -> no AI call; the pasted page's live text
        # is too thin to compare -> not asked for again; only the removed page is skipped
        calls_before_again = llm.calls
        again = await refresh_engine.create_run(engine, uid, mode="ingest")
        again_done = await refresh_engine.run_refresh(
            engine, settings, redis, fetcher, llm, again.id
        )
        assert again_done.counts == {"done": 2, "skipped": 1}
        assert llm.calls == calls_before_again
        by_again = {i.url: i for i in await refresh_engine.list_items(engine, again.id)}
        assert by_again[URL_OK].result == {"unchanged": True}
        assert by_again[URL_THIN].result == {"unverifiable": True}

        # scoped refresh of that intake: its two source pages are re-read. The
        # unchanged one is skipped without an AI call; the pasted one is still
        # thin when fetched live, so it asks for a fresh paste (pasted text is
        # never silently reused)
        calls_before = llm.calls
        refresh = await refresh_engine.create_run(
            engine, uid, mode="refresh", intake_ids=[intakes[0].id]
        )
        assert refresh.scope == {"intake_ids": [intakes[0].id]}
        finished = await refresh_engine.run_refresh(
            engine, settings, redis, fetcher, llm, refresh.id
        )
        assert finished.status == "completed_with_errors"
        assert finished.counts == {"done": 1, "needs_paste": 1}
        assert llm.calls == calls_before
        by_url = {i.url: i for i in await refresh_engine.list_items(engine, refresh.id)}
        assert by_url[URL_OK].result == {"unchanged": True}
        assert by_url[URL_THIN].state == "needs_paste"

        # discovery bookkeeping: gone rows can't be accepted/ignored by an admin
        ids = [r.id for r in (await course_discovery.list_discovered(engine, uid)).items]
        assert await course_discovery.set_state(engine, uid, ids, "ignored") == 3
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": uid},
            )
        await engine.dispose()


def test_refresh_engine_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_scenario(monkeypatch))
