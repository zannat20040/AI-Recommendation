"""Smoke test: discovery persistence + scoped apply_page on the BLANK local DB."""

import asyncio
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import course_discovery, course_ingest, courses
from app.services.course_extraction import VerifiedCourse, VerifiedIntake, VerifiedPage
from app.services.sitemap_discovery import UrlLabel, UrlLabelBatch

pytestmark = pytest.mark.smoke

SITEMAP = (
    b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    b"<url><loc>https://x.ac.uk/courses/msc-a</loc><lastmod>2026-01-01</lastmod></url>"
    b"<url><loc>https://x.ac.uk/courses/msc-b</loc></url>"
    b"<url><loc>https://x.ac.uk/fees</loc></url></urlset>"
)


class SitemapFetcher:
    def __init__(self) -> None:
        self.sitemap = SITEMAP

    async def fetch_bytes(self, url: str) -> tuple[int | None, bytes]:
        return (200, self.sitemap) if url.endswith("/sitemap.xml") else (404, b"")


class LabelLLM:
    async def generate_structured(self, *, system: str, user: str, schema: Any) -> Any:
        urls = [line.split(": ", 1)[1] for line in user.splitlines()[1:]]
        return UrlLabelBatch(
            items=[
                UrlLabel(
                    index=i,
                    category="fees" if u.endswith("/fees") else "course_detail",
                    course_name_hint=None if u.endswith("/fees") else "MSc",
                )
                for i, u in enumerate(urls)
            ]
        )


def _page(months: tuple[int, ...]) -> VerifiedPage:
    return VerifiedPage(
        is_course_page=True,
        courses=[
            VerifiedCourse(
                course_name="MSc A",
                degree_level="MSc",
                campus="London",
                study_mode="Full-time",
                duration="1 year",
                intakes=[
                    VerifiedIntake(
                        intake_month=m,
                        intake_year=2027,
                        data=courses.IntakeData(fees=f"fee for {m}"),
                    )
                    for m in months
                ],
            )
        ],
    )


async def _scenario() -> None:
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    uid = f"uni-disc-smoke-{uuid4().hex[:8]}"
    fetcher = SitemapFetcher()
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata (master_university_id, university_name) "
                    "VALUES (:id, 'Disc Smoke')"
                ),
                {"id": uid},
            )
            await conn.execute(
                text(
                    "INSERT INTO university_whitelist_urls (master_university_id, url, "
                    "normalized_url, status) VALUES (:id, 'https://x.ac.uk/home', "
                    "'https://x.ac.uk/home', 'active')"
                ),
                {"id": uid},
            )
        base = await course_discovery.resolve_base_url(engine, uid, None)
        assert base == "https://x.ac.uk/home"  # legacy fallback: first active whitelist link
        await course_discovery.set_official_website(engine, uid, "https://x.ac.uk")
        assert await course_discovery.resolve_base_url(engine, uid, None) == "https://x.ac.uk"

        first = await course_discovery.discover(engine, fetcher, LabelLLM(), uid, base)
        assert (first.new, first.gone, first.changed) == (3, 0, 0)
        assert first.by_category == {"course_detail": 2, "fees": 1}

        page = await course_discovery.list_discovered(engine, uid, state="new")
        ids = [i.id for i in page.items if i.category == "course_detail"]
        assert await course_discovery.set_state(engine, uid, ids, "accepted") == 2

        # msc-b disappears, msc-a's lastmod changes: gone + changed, accepted state kept
        fetcher.sitemap = SITEMAP.replace(b"2026-01-01", b"2026-06-01").replace(
            b"<url><loc>https://x.ac.uk/courses/msc-b</loc></url>", b""
        )
        second = await course_discovery.discover(engine, fetcher, LabelLLM(), uid, base)
        assert (second.new, second.gone, second.changed) == (0, 1, 1)
        gone = await course_discovery.list_discovered(engine, uid, state="gone")
        assert [i.url for i in gone.items] == ["https://x.ac.uk/courses/msc-b"]
        assert await course_discovery.set_state(engine, uid, [gone.items[0].id], "ignored") == 0

        # scoped apply: only the Oct intake is touched; the Feb one is left alone
        await course_ingest.apply_page(
            engine, uid, "https://x.ac.uk/courses/msc-a", _page((2, 10)), content_hash="h"
        )
        course = (await courses.list_courses(engine, uid)).items[0]
        intakes = {i.intake_month: i for i in await courses.list_intakes(engine, uid, course.id)}
        new_page = VerifiedPage(
            is_course_page=True,
            courses=[
                _page((2, 10))
                .courses[0]
                .model_copy(
                    update={
                        "intakes": [
                            VerifiedIntake(
                                intake_month=m,
                                intake_year=2027,
                                data=courses.IntakeData(fees=f"NEW fee for {m}"),
                            )
                            for m in (2, 10, 6)
                        ]
                    }
                )
            ],
        )
        report = await course_ingest.apply_page(
            engine,
            uid,
            "https://x.ac.uk/courses/msc-a",
            new_page,
            content_hash="h2",
            only_intake_ids={intakes[10].id},
        )
        assert report.intake_ids == [intakes[10].id] and report.intakes_created == 0
        after = {i.intake_month: i for i in await courses.list_intakes(engine, uid, course.id)}
        assert set(after) == {2, 10}  # June not created by a scoped refresh
        assert after[10].data.fees == "NEW fee for 10"
        assert after[2].data.fees == "fee for 2"  # untouched
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": uid},
            )
        await engine.dispose()


def test_discovery_persistence_and_scoped_apply() -> None:
    asyncio.run(_scenario())
