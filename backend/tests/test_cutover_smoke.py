"""Smoke test: scrape twice, then cutover — against real Postgres.

Pinecone is mocked; every database write is real. Proves the supersede
contract end to end: the second scrape marks the first batch's still-staging
chunks superseded (same transaction as the new inserts), and cutover promotes
ONLY the second batch — the first batch never reaches 'scraped'.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings, get_settings
from app.services import cutover
from app.services.scraping import ChunkSource, insert_staging_chunks

pytestmark = pytest.mark.smoke


def _source(content: str) -> ChunkSource:
    return ChunkSource(
        source_type="url",
        content=content,
        data_type="tuition_fees",
        source_url="https://x.ac.uk/fees",
    )


def _patch_no_tagging(monkeypatch: pytest.MonkeyPatch) -> None:
    """These smoke tests verify the real supersede/cutover contract, not chunk
    tagging -- stub classification to skip any real LLM call."""

    async def fake_classify(llm: object, chunk_text: str) -> list[str]:
        return []

    monkeypatch.setattr("app.services.scraping.classify_chunk_programs_or_empty", fake_classify)


async def _seed(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Cutover Smoke University')"
            ),
            {"id": university_id},
        )
        await conn.execute(
            text(
                "INSERT INTO university_whitelist_urls (master_university_id, url, normalized_url) "
                "VALUES (:id, 'https://x.ac.uk/fees', 'x.ac.uk/fees')"
            ),
            {"id": university_id},
        )


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    try:
        _patch_no_tagging(monkeypatch)
        await _seed(engine, university_id)

        # scrape #1 and scrape #2, no cutover in between
        first, first_superseded = await insert_staging_chunks(
            engine, None, university_id, [_source("Annual tuition is 15,000 GBP (2026 intake).")]  # type: ignore[arg-type]
        )
        assert first_superseded == 0
        second, second_superseded = await insert_staging_chunks(
            engine, None, university_id, [_source("Annual tuition is 16,000 GBP (2027 intake).")]  # type: ignore[arg-type]
        )
        assert second_superseded == len(first)  # scrape #2 retired scrape #1's batch

        pinecone_statuses: dict[int, str] = {}

        def fake_set_pinecone(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
            pinecone_statuses.update(statuses)

        async def fake_invalidate(redis: object, university_id: str) -> None:
            pass

        monkeypatch.setattr("app.services.cutover._set_pinecone_status_sync", fake_set_pinecone)
        monkeypatch.setattr(
            "app.services.cutover.search_cache.invalidate_university", fake_invalidate
        )

        report = await cutover.run_cutover(engine, settings, None, university_id)  # type: ignore[arg-type]

        assert report.success is True, report.error
        assert report.promoted_chunks == len(second)  # only the newest batch promoted
        promoted = {cid for cid, st in pinecone_statuses.items() if st == "scraped"}
        assert promoted == {chunk.chunk_id for chunk in second}
        assert not promoted & {chunk.chunk_id for chunk in first}

        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT chunk_id, status, superseded_at FROM university_chunks "
                        "WHERE master_university_id = :id"
                    ),
                    {"id": university_id},
                )
            ).all()
        by_id = {row.chunk_id: row for row in rows}
        for chunk in first:  # batch 1: still staging, marked superseded, never live
            assert by_id[chunk.chunk_id].status == "staging"
            assert by_id[chunk.chunk_id].superseded_at is not None
        for chunk in second:  # batch 2: live
            assert by_id[chunk.chunk_id].status == "scraped"
            assert by_id[chunk.chunk_id].superseded_at is None
    finally:
        # smoke-test data hygiene: cascade removes this test's chunks + whitelist rows
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": university_id},
            )
        await engine.dispose()


def test_cutover_promotes_only_the_newest_scrape_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_scenario(monkeypatch))


# ── removal supersedes: a removed source's staging chunks never promote,
#    even when a cutover runs immediately after the removal (no scrape between) ──


def _pdf_source(pdf_id: str, section_id: int, content: str) -> ChunkSource:
    return ChunkSource(source_type="pdf", content=content, pdf_id=pdf_id, pdf_section_id=section_id)


async def _seed_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Removal Smoke University')"
            ),
            {"id": university_id},
        )


async def _seed_whitelist_url(engine: AsyncEngine, university_id: str, url: str) -> int:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO university_whitelist_urls "
                    "(master_university_id, url, normalized_url) "
                    "VALUES (:id, :url, :url) RETURNING id"
                ),
                {"id": university_id, "url": url},
            )
        ).one()
    return int(row.id)


async def _seed_pdf_with_section(
    engine: AsyncEngine, university_id: str, pdf_id: str, section_index: int
) -> int:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_pdf_sources "
                "(pdf_id, master_university_id, original_filename, storage_path) "
                "VALUES (:pdf_id, :id, 'smoke.pdf', 'local://smoke.pdf')"
            ),
            {"pdf_id": pdf_id, "id": university_id},
        )
        row = (
            await conn.execute(
                text(
                    "INSERT INTO university_pdf_sections "
                    "(pdf_id, master_university_id, section_index, heading, content) "
                    "VALUES (:pdf_id, :id, :section_index, 'FEES', 'body') RETURNING id"
                ),
                {"pdf_id": pdf_id, "id": university_id, "section_index": section_index},
            )
        ).one()
    return int(row.id)


async def _cleanup_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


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


async def _assert_never_promoted(engine: AsyncEngine, chunk_ids: list[int]) -> None:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT status, superseded_at IS NOT NULL AS superseded "
                    "FROM university_chunks WHERE chunk_id = ANY(:ids)"
                ),
                {"ids": chunk_ids},
            )
        ).all()
    assert rows, "expected chunks to still exist (flagged/superseded, never deleted)"
    for row in rows:
        assert row.status == "staging"  # never promoted to live
        assert row.superseded is True  # retired by the removal


async def _removed_url_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    try:
        from app.services import whitelist

        _patch_no_tagging(monkeypatch)
        await _seed_university(engine, university_id)
        fees_id = await _seed_whitelist_url(engine, university_id, "https://x.ac.uk/fees")
        await _seed_whitelist_url(engine, university_id, "https://x.ac.uk/housing")
        staged, _ = await insert_staging_chunks(
            engine,
            None,  # type: ignore[arg-type]
            university_id,
            [
                ChunkSource(
                    source_type="url",
                    content="Annual tuition for international students is 15,000 GBP.",
                    source_url="https://x.ac.uk/fees",
                ),
                ChunkSource(
                    source_type="url",
                    content="Halls of residence cost 6,000 GBP per year, bills included.",
                    source_url="https://x.ac.uk/housing",
                ),
            ],
        )
        fees_chunks = [c.chunk_id for c in staged if c.source_url == "https://x.ac.uk/fees"]

        async def fake_invalidate(redis: object, university_id: str) -> None:
            pass

        monkeypatch.setattr(
            "app.services.whitelist.search_cache.invalidate_university", fake_invalidate
        )

        removed = await whitelist.flag_url_removed(
            engine, settings, None, university_id, fees_id  # type: ignore[arg-type]
        )
        assert removed.chunks_superseded == len(fees_chunks)

        report = await _run_cutover_with_fake_pinecone(monkeypatch, engine, settings, university_id)

        assert report.success is True, report.error
        assert report.promoted_chunks == len(staged) - len(fees_chunks)
        await _assert_never_promoted(engine, fees_chunks)
    finally:
        await _cleanup_university(engine, university_id)


def test_cutover_after_url_removal_never_promotes_its_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_removed_url_scenario(monkeypatch))


async def _removed_section_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    pdf_id = f"pdf-smoke-{uuid4().hex[:8]}"
    try:
        from app.services import pdf_sections

        _patch_no_tagging(monkeypatch)
        await _seed_university(engine, university_id)
        section_a = await _seed_pdf_with_section(engine, university_id, pdf_id, 0)
        async with engine.begin() as conn:
            section_b = (
                await conn.execute(
                    text(
                        "INSERT INTO university_pdf_sections "
                        "(pdf_id, master_university_id, section_index, heading, content) "
                        "VALUES (:pdf_id, :id, 1, 'HOUSING', 'body') RETURNING id"
                    ),
                    {"pdf_id": pdf_id, "id": university_id},
                )
            ).one()[0]
        staged, _ = await insert_staging_chunks(
            engine,
            None,  # type: ignore[arg-type]
            university_id,
            [
                _pdf_source(
                    pdf_id, section_a, "Tuition fees are 15,000 GBP per year for this course."
                ),
                _pdf_source(pdf_id, section_b, "Accommodation in halls costs 6,000 GBP per year."),
            ],
        )
        section_a_chunks = [c.chunk_id for c in staged if c.pdf_section_id == section_a]

        removed = await pdf_sections.flag_section_removed(engine, university_id, pdf_id, section_a)
        assert removed.chunks_superseded == len(section_a_chunks)

        report = await _run_cutover_with_fake_pinecone(monkeypatch, engine, settings, university_id)

        assert report.success is True, report.error
        assert report.promoted_chunks == len(staged) - len(section_a_chunks)
        await _assert_never_promoted(engine, section_a_chunks)
    finally:
        await _cleanup_university(engine, university_id)


def test_cutover_after_section_removal_never_promotes_its_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_removed_section_scenario(monkeypatch))


async def _removed_pdf_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    pdf_a = f"pdf-smoke-{uuid4().hex[:8]}"
    pdf_b = f"pdf-smoke-{uuid4().hex[:8]}"
    try:
        from app.services import pdf_sources

        _patch_no_tagging(monkeypatch)
        await _seed_university(engine, university_id)
        section_a = await _seed_pdf_with_section(engine, university_id, pdf_a, 0)
        section_b = await _seed_pdf_with_section(engine, university_id, pdf_b, 0)
        staged, _ = await insert_staging_chunks(
            engine,
            None,  # type: ignore[arg-type]
            university_id,
            [
                _pdf_source(
                    pdf_a, section_a, "This fee schedule lists per-course tuition figures."
                ),
                _pdf_source(
                    pdf_b, section_b, "This prospectus describes scholarships up to 5,000 GBP."
                ),
            ],
        )
        pdf_a_chunks = [c.chunk_id for c in staged if c.pdf_id == pdf_a]

        removed = await pdf_sources.flag_pdf_removed(engine, university_id, pdf_a)
        assert removed.chunks_superseded == len(pdf_a_chunks)

        report = await _run_cutover_with_fake_pinecone(monkeypatch, engine, settings, university_id)

        assert report.success is True, report.error
        assert report.promoted_chunks == len(staged) - len(pdf_a_chunks)
        await _assert_never_promoted(engine, pdf_a_chunks)
    finally:
        await _cleanup_university(engine, university_id)


def test_cutover_after_pdf_removal_never_promotes_its_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_removed_pdf_scenario(monkeypatch))
