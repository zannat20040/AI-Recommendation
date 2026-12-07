"""Server-side paging and search for one university's course list."""

import asyncio
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import app
from app.services import course_entries
from tests.conftest import ADMIN_AUTH_HEADERS
from tests.test_course_entries import _BARE_MINIMUM_FIELDS

# 25 filler courses plus three with their own names, so there are two pages.
_NAMES = [f"Course {n:02d}" for n in range(25)] + ["Zoology 100% online", "Zoology_x", "art"]


def _run_sql(statements: list[str], university_id: str) -> None:
    async def _go() -> None:
        engine = create_async_engine(get_settings().database_url)
        async with engine.begin() as conn:
            for statement in statements:
                await conn.execute(text(statement), {"id": university_id})
        await engine.dispose()

    asyncio.run(_go())


def _seed(university_id: str) -> None:
    async def _go() -> None:
        engine = create_async_engine(get_settings().database_url)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata (master_university_id, university_name) "
                    "VALUES (:id, 'Test University')"
                ),
                {"id": university_id},
            )
        for name in _NAMES:
            details = dict(_BARE_MINIMUM_FIELDS["course_details"], course_name=name)
            fields = course_entries.CourseEntryFields.model_validate(
                dict(_BARE_MINIMUM_FIELDS, course_details=details)
            )
            await course_entries.create_course_entry(engine, university_id, fields)
        await engine.dispose()

    asyncio.run(_go())


def test_course_page_pages_searches_and_returns_one_entry() -> None:
    university_id = f"uni-course-page-{uuid4().hex[:8]}"
    _seed(university_id)
    base = f"/universities/{university_id}/course-entries"
    try:
        with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
            every = client.get(base).json()
            first = client.get(f"{base}/page").json()
            second = client.get(f"{base}/page", params={"page": 2}).json()

            # same order as the full list, 20 rows a page, nothing hidden from the count
            assert [e["id"] for e in first["items"] + second["items"]] == [e["id"] for e in every]
            assert len(first["items"]) == 20
            assert (first["total"], first["total_all"], first["total_pages"]) == (28, 28, 2)
            assert first["matching_ids"] == [e["id"] for e in every]

            # past the last page gives the last page
            assert client.get(f"{base}/page", params={"page": 9}).json()["page"] == 2

            def names(search: str) -> list[str]:
                body = client.get(f"{base}/page", params={"search": search}).json()
                assert body["total_all"] == 28
                return [e["course_name"] for e in body["items"]]

            assert names("ZOOLOGY") == ["Zoology 100% online", "Zoology_x"]
            # % and _ are ordinary characters, not wildcards
            assert names("100%") == ["Zoology 100% online"]
            assert names("y_x") == ["Zoology_x"]
            assert names("nothing like this") == []
            assert len(names("   ")) == 20

            # name and degree level are searched as one line, as the page did before
            level = every[0]["degree_level"]
            assert names(f"art {level}") == ["art"]

            one = every[-1]
            assert client.get(f"{base}/{one['id']}").json()["course_name"] == one["course_name"]
            other = f"/universities/uni-someone-else/course-entries/{one['id']}"
            assert client.get(other).status_code == 404
    finally:
        _run_sql(
            [
                "DELETE FROM university_pdf_course_entries WHERE master_university_id = :id",
                "DELETE FROM university_metadata WHERE master_university_id = :id",
            ],
            university_id,
        )
