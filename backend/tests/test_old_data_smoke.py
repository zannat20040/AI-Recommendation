"""Smoke test: "Delete old data" against real Postgres with a throwaway university.

Excluded from the default run; `pytest -m smoke`. Pinecone is replaced by a
recorder that also proves the rows still existed when the vectors were deleted.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import courses, old_data

pytestmark = pytest.mark.smoke


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    uid = f"uni-olddata-smoke-{uuid4().hex[:8]}"
    old_pdf, new_pdf = f"old-{uid}"[:50], f"new-{uid}"[:50]
    vector_calls: list[tuple[int, int]] = []

    async def count(table: str) -> int:
        async with engine.connect() as conn:
            sql = f"SELECT COUNT(*) FROM {table} WHERE master_university_id = :id"
            return (await conn.execute(text(sql), {"id": uid})).scalar_one()

    async def fake_vectors(settings_: object, ids: list[int]) -> None:
        vector_calls.append((len(ids), await count("university_chunks")))

    async def no_op(redis: object, university_id: str) -> None:
        return None

    monkeypatch.setattr("app.services.admin_actions._delete_synced_vectors", fake_vectors)
    monkeypatch.setattr("app.services.search_cache.invalidate_university", no_op)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata "
                    "(master_university_id, university_name, min_ielts_required) "
                    "VALUES (:id, 'Old Data Smoke University', 6.0)"
                ),
                {"id": uid},
            )
            await conn.execute(
                text(
                    "INSERT INTO university_whitelist_urls "
                    "(master_university_id, url, normalized_url) "
                    "VALUES (:id, 'https://smoke.example.ac.uk/fees', 'smoke.example.ac.uk/fees')"
                ),
                {"id": uid},
            )
            for pdf_id in (old_pdf, new_pdf):
                await conn.execute(
                    text(
                        "INSERT INTO university_pdf_sources "
                        "(pdf_id, master_university_id, original_filename, extracted_text) "
                        "VALUES (:p, :id, 'a.pdf', 'text')"
                    ),
                    {"p": pdf_id, "id": uid},
                )
            for source_type, pdf_id in (("url", None), ("pdf", old_pdf), ("pdf", new_pdf)):
                await conn.execute(
                    text(
                        "INSERT INTO university_chunks (master_university_id, source_type, "
                        "pdf_id, raw_chunked_data, status) "
                        "VALUES (:id, :t, :p, 'chunk', 'scraped')"
                    ),
                    {"id": uid, "t": source_type, "p": pdf_id},
                )
        course = await courses.create_course(
            engine, uid, courses.CourseCreate(course_name="MSc Test", degree_level="MSc")
        )
        intake = await courses.create_intake(
            engine, uid, course.id, courses.IntakeCreate(intake_month=9, intake_year=2027)
        )
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE course_intake SET pushed_pdf_source_id = :p WHERE id = :i"),
                {"p": new_pdf, "i": intake.id},
            )

        before = await old_data.preview(engine, uid)
        assert (before.links, before.pdfs, before.live_chunks, before.new_live_chunks) == (
            1,
            1,
            2,
            1,
        )
        assert before.requirement_values == 1

        report = await old_data.delete_old_data(engine, settings, None, uid, False)  # type: ignore[arg-type]
        assert report.success, report.error
        assert (report.chunks_deleted, report.pdfs_deleted, report.urls_deleted) == (2, 1, 1)
        assert vector_calls == [(2, 3)]

        assert await count("university_metadata") == 1
        assert await count("course") == 1
        assert await count("university_chunks") == 1
        assert await count("university_pdf_sources") == 1
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT official_website, min_ielts_required FROM university_metadata "
                        "WHERE master_university_id = :id"
                    ),
                    {"id": uid},
                )
            ).one()
        assert row.official_website == "https://smoke.example.ac.uk/"
        assert row.min_ielts_required == 6.0

        await old_data.delete_old_data(engine, settings, None, uid, True)  # type: ignore[arg-type]
        assert (await old_data.preview(engine, uid)).requirement_values == 0
    finally:
        async with engine.begin() as conn:
            for table in ("university_chunks", "university_metadata"):
                await conn.execute(
                    text(f"DELETE FROM {table} WHERE master_university_id = :id"), {"id": uid}
                )
        await engine.dispose()


def test_old_data_is_deleted_and_intake_data_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_scenario(monkeypatch))
