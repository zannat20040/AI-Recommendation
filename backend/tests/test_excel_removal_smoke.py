"""Smoke test: Remove Excel data, against real Postgres.

Real scenario from the design doc: an excel-imported university gets real
scraped content added alongside it (coexistence, unaffected by cutover --
cutover.py needs zero changes since its own retire logic only ever matches
source_type='url'/'pdf'), then Remove Excel data flags only the excel
chunks and flips data_source, then Purge (existing, unmodified) hard-deletes
what got flagged -- exactly like any other retired content.

Pinecone is mocked throughout (same convention as test_cutover_smoke.py and
test_admin_actions.py); every database write is real.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings, get_settings
from app.services import admin_actions, cutover, excel_removal, universities
from app.services.scraping import ChunkSource, insert_staging_chunks
from app.services.universities import UniversityCreate

pytestmark = pytest.mark.smoke


def _patch_no_tagging(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_classify_batch(llm: object, chunk_texts: list[str]) -> list[list[str]]:
        return [[] for _ in chunk_texts]

    monkeypatch.setattr("app.services.scraping.classify_chunk_programs_batch", fake_classify_batch)


async def _run_cutover_with_fake_pinecone(
    monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine, settings: Settings, university_id: str
) -> cutover.CutoverReport:
    monkeypatch.setattr(
        "app.services.cutover._set_pinecone_status_sync",
        lambda settings, statuses, confirm: None,
    )

    async def fake_invalidate(redis: object, university_id: str) -> None:
        pass

    monkeypatch.setattr("app.services.cutover.search_cache.invalidate_university", fake_invalidate)
    return await cutover.run_cutover(engine, settings, None, university_id)  # type: ignore[arg-type]


async def _chunk_rows(engine: AsyncEngine, university_id: str) -> list[object]:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT chunk_id, source_type, status FROM university_chunks "
                    "WHERE master_university_id = :id ORDER BY chunk_id"
                ),
                {"id": university_id},
            )
        ).all()


async def _data_source(engine: AsyncEngine, university_id: str) -> str:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT data_source FROM university_metadata "
                    "WHERE master_university_id = :id"
                ),
                {"id": university_id},
            )
        ).first()
    assert row is not None
    return row.data_source


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id: str | None = None
    try:
        _patch_no_tagging(monkeypatch)

        # ── seed: an excel-imported university, real excel chunk promoted
        # live exactly the way excel_import.py's real pipeline does it
        # (insert_staging_chunks -> run_cutover) ──
        created = await universities.create_university(
            engine,
            UniversityCreate(
                university_name=f"Excel Removal Smoke Uni {uuid4().hex[:6]}",
                country="United Kingdom",
                data_source="excel_import",
            ),
        )
        university_id = created.master_university_id
        excel_staged, _ = await insert_staging_chunks(
            engine,
            None,  # type: ignore[arg-type]
            university_id,
            [ChunkSource(source_type="excel", content="Real excel-derived narrative content.")],
        )
        report1 = await _run_cutover_with_fake_pinecone(
            monkeypatch, engine, settings, university_id
        )
        assert report1.success is True, report1.error
        assert report1.promoted_chunks == len(excel_staged)
        assert await _data_source(engine, university_id) == "excel_import"

        # ── real scraped content added alongside, cut over normally --
        # confirms coexistence, zero special-casing needed in cutover.py ──
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_whitelist_urls "
                    "(master_university_id, url, normalized_url) "
                    "VALUES (:id, 'https://real-uni.ac.uk/fees', 'real-uni.ac.uk/fees')"
                ),
                {"id": university_id},
            )
        url_staged, _ = await insert_staging_chunks(
            engine,
            None,  # type: ignore[arg-type]
            university_id,
            [
                ChunkSource(
                    source_type="url",
                    content="Real scraped tuition content: 18,000 GBP per year.",
                    source_url="https://real-uni.ac.uk/fees",
                )
            ],
        )
        report2 = await _run_cutover_with_fake_pinecone(
            monkeypatch, engine, settings, university_id
        )
        assert report2.success is True, report2.error
        assert report2.promoted_chunks == len(url_staged)

        rows = await _chunk_rows(engine, university_id)
        by_type = {row.source_type: row for row in rows}
        assert by_type["excel"].status == "scraped"  # untouched by the url cutover
        assert by_type["url"].status == "scraped"  # the new real content, live
        assert len(rows) == 2  # real coexistence, nothing superseded/flagged yet

        # ── Remove Excel data: flags only the excel chunk, flips data_source ──
        monkeypatch.setattr(
            "app.services.cutover._set_pinecone_status_sync",
            lambda settings, statuses, confirm: None,
        )

        async def fake_invalidate(redis: object, university_id: str) -> None:
            pass

        monkeypatch.setattr(
            "app.services.excel_removal.search_cache.invalidate_university", fake_invalidate
        )
        report = await excel_removal.remove_excel_data(
            engine, settings, None, university_id  # type: ignore[arg-type]
        )
        assert report.chunks_flagged == 1
        assert report.data_source == "scraped"
        assert await _data_source(engine, university_id) == "scraped"

        rows = await _chunk_rows(engine, university_id)
        by_type = {row.source_type: row for row in rows}
        assert by_type["excel"].status == "flagged"  # real-flagged, not deleted yet
        assert by_type["url"].status == "scraped"  # completely unaffected

        # ── existing Purge cleans up the now-flagged excel chunk normally --
        # no new cleanup logic, exactly the same as any other retired content ──
        deleted_vector_ids: list[int] = []

        def fake_delete_vectors(settings: Settings, chunk_ids: list[int]) -> None:
            deleted_vector_ids.extend(chunk_ids)

        monkeypatch.setattr("app.services.admin_actions._delete_vectors_sync", fake_delete_vectors)

        async def fake_invalidate2(redis: object, university_id: str) -> None:
            pass

        monkeypatch.setattr(
            "app.services.admin_actions.search_cache.invalidate_university", fake_invalidate2
        )
        purge_report = await admin_actions.purge_university(
            engine, settings, None, university_id  # type: ignore[arg-type]
        )
        assert purge_report.success is True, purge_report.error
        assert purge_report.chunks_deleted == 1
        assert by_type["excel"].chunk_id in deleted_vector_ids

        rows = await _chunk_rows(engine, university_id)
        assert len(rows) == 1  # only the real, still-live url chunk survives
        assert rows[0].source_type == "url"
        assert rows[0].status == "scraped"
    finally:
        if university_id is not None:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                    {"id": university_id},
                )
        await engine.dispose()


def test_remove_excel_data_then_purge_leaves_real_scraped_content_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_scenario(monkeypatch))
