"""Smoke test: Sprint 8 Part B's one-off backfill script, against real Postgres.

Pinecone is mocked. Proves the real contract: untagged, non-superseded chunks
get classified and their detected_program_tags column updated; only chunks
with pinecone_status='synced' get a (mocked) Pinecone metadata push; a chunk
already tagged, or superseded, is left alone.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from scripts.backfill_chunk_program_tags import run_backfill

pytestmark = pytest.mark.smoke


async def _seed_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Backfill Smoke University')"
            ),
            {"id": university_id},
        )


async def _seed_chunk(
    engine: AsyncEngine,
    university_id: str,
    content: str,
    *,
    pinecone_status: str = "synced",
    detected_program_tags: list[str] | None = None,
    superseded: bool = False,
    source_type: str = "url",
) -> int:
    # source_type='url' by default (matches the default-mode tests below,
    # which never cared about source_type before the --target-empty scoping
    # fix) -- the --target-empty-specific scenarios pass source_type='excel'
    # explicitly, since that's the only real population that mode is meant
    # to touch (docs/roadmap.md §9.12's addendum; see the script's own
    # updated comment on _SELECT_EMPTY_TAGGED_CHUNKS).
    source_url = "https://x.ac.uk/fees" if source_type == "url" else None
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO university_chunks "
                    "(master_university_id, source_type, source_url, raw_chunked_data, "
                    " status, pinecone_status, detected_program_tags, superseded_at) "
                    "VALUES (:uid, :source_type, :source_url, :content, 'scraped', "
                    " :pinecone_status, :tags, CASE WHEN :superseded THEN CURRENT_TIMESTAMP END) "
                    "RETURNING chunk_id"
                ),
                {
                    "uid": university_id,
                    "source_type": source_type,
                    "source_url": source_url,
                    "content": content,
                    "pinecone_status": pinecone_status,
                    "tags": detected_program_tags,
                    "superseded": superseded,
                },
            )
        ).one()
    return row.chunk_id


async def _cleanup_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)
        synced_id = await _seed_chunk(
            engine, university_id, "MSc Data Science entry requirements.", pinecone_status="synced"
        )
        orphaned_id = await _seed_chunk(
            engine,
            university_id,
            "Halls of residence cost 6,000 GBP per year.",
            pinecone_status="orphaned",
        )
        already_tagged_id = await _seed_chunk(
            engine, university_id, "Already tagged content.", detected_program_tags=["MBA"]
        )
        superseded_id = await _seed_chunk(
            engine, university_id, "Superseded content, never backfilled.", superseded=True
        )

        classify_calls: list[str] = []

        async def fake_classify(llm: object, chunk_text: str) -> list[str]:
            classify_calls.append(chunk_text)
            return ["MSc Data Science"] if "Data Science" in chunk_text else []

        pinecone_updates: dict[int, list[str]] = {}

        def fake_pinecone_update(settings: object, chunk_id: int, tags: list[str]) -> None:
            pinecone_updates[chunk_id] = tags

        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags.classify_chunk_programs_or_empty", fake_classify
        )
        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags._update_pinecone_metadata_sync",
            fake_pinecone_update,
        )
        monkeypatch.setattr("scripts.backfill_chunk_program_tags.get_settings", lambda: settings)

        result = await run_backfill(limit=None, master_university_id=university_id)

        # only the two untagged, non-superseded rows were classified
        assert result["chunks_tagged"] == 2
        assert len(classify_calls) == 2

        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT chunk_id, detected_program_tags FROM university_chunks "
                        "WHERE master_university_id = :uid ORDER BY chunk_id"
                    ),
                    {"uid": university_id},
                )
            ).all()
        tags_by_id = {row.chunk_id: row.detected_program_tags for row in rows}

        assert tags_by_id[synced_id] == ["MSc Data Science"]
        assert tags_by_id[orphaned_id] == []
        assert tags_by_id[already_tagged_id] == ["MBA"]  # untouched -- not re-classified
        assert tags_by_id[superseded_id] is None  # untouched -- not backfilled

        # Pinecone metadata push only for the synced row
        assert pinecone_updates == {synced_id: ["MSc Data Science"]}
    finally:
        await _cleanup_university(engine, university_id)


def test_backfill_tags_untagged_chunks_and_only_pushes_pinecone_for_synced_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_scenario(monkeypatch))


async def _target_empty_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    """--target-empty must select detected_program_tags = '{}' rows and leave
    the NULL/already-tagged rows the default (IS NULL) mode would touch
    completely alone -- proves the two modes don't cross-contaminate."""
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)
        null_id = await _seed_chunk(
            engine, university_id, "Never tagged content.", source_type="excel"
        )
        empty_id = await _seed_chunk(
            engine,
            university_id,
            "MSc Data Science entry requirements.",
            detected_program_tags=[],
            source_type="excel",
        )
        tagged_id = await _seed_chunk(
            engine,
            university_id,
            "Already tagged content.",
            detected_program_tags=["MBA"],
            source_type="excel",
        )

        classify_calls: list[str] = []

        async def fake_classify(llm: object, chunk_text: str) -> list[str]:
            classify_calls.append(chunk_text)
            return ["MSc Data Science"] if "Data Science" in chunk_text else []

        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags.classify_chunk_programs_or_empty", fake_classify
        )
        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags._update_pinecone_metadata_sync", lambda *a: None
        )
        monkeypatch.setattr("scripts.backfill_chunk_program_tags.get_settings", lambda: settings)

        result = await run_backfill(
            limit=None, master_university_id=university_id, target_empty=True
        )

        # only the empty-array row was reclassified -- NULL and already-tagged
        # rows are untouched by --target-empty, exactly as the default mode's
        # NULL-only selection is untouched by the empty-array rows
        assert result["chunks_tagged"] == 1
        assert classify_calls == ["MSc Data Science entry requirements."]

        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT chunk_id, detected_program_tags FROM university_chunks "
                        "WHERE master_university_id = :uid ORDER BY chunk_id"
                    ),
                    {"uid": university_id},
                )
            ).all()
        tags_by_id = {row.chunk_id: row.detected_program_tags for row in rows}

        assert tags_by_id[null_id] is None  # untouched -- --target-empty never selects NULL
        assert tags_by_id[empty_id] == ["MSc Data Science"]  # reclassified
        assert tags_by_id[tagged_id] == ["MBA"]  # untouched -- not empty
    finally:
        await _cleanup_university(engine, university_id)


def test_backfill_target_empty_selects_empty_array_rows_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_target_empty_scenario(monkeypatch))


async def _target_empty_excel_scoping_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real regression test for the 2026-08-02 fix (docs/roadmap.md §9.12's
    addendum): --target-empty must NEVER select a non-excel chunk, even one
    that genuinely has empty tags and would otherwise look like a legitimate
    candidate. Before the fix, _SELECT_EMPTY_TAGGED_CHUNKS had no source_type
    filter at all -- a real --limit 250 run against production confirmed all
    250 selected chunks were source_type='url'/'scraped'-origin, zero
    'excel', because ORDER BY chunk_id ASC always favors the oldest
    (original, already-correctly-tagged) universities' low chunk_ids."""
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)
        url_empty_id = await _seed_chunk(
            engine,
            university_id,
            "Real scraped content, genuinely empty tags.",
            detected_program_tags=[],
            source_type="url",
        )
        excel_empty_id = await _seed_chunk(
            engine,
            university_id,
            "MSc Data Science entry requirements.",
            detected_program_tags=[],
            source_type="excel",
        )

        classify_calls: list[str] = []

        async def fake_classify(llm: object, chunk_text: str) -> list[str]:
            classify_calls.append(chunk_text)
            return ["MSc Data Science"] if "Data Science" in chunk_text else []

        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags.classify_chunk_programs_or_empty", fake_classify
        )
        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags._update_pinecone_metadata_sync", lambda *a: None
        )
        monkeypatch.setattr("scripts.backfill_chunk_program_tags.get_settings", lambda: settings)

        result = await run_backfill(
            limit=None, master_university_id=university_id, target_empty=True
        )

        # only the excel chunk was ever a candidate -- the real url chunk,
        # despite having genuinely empty tags, is never touched
        assert result["chunks_tagged"] == 1
        assert classify_calls == ["MSc Data Science entry requirements."]

        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT chunk_id, detected_program_tags FROM university_chunks "
                        "WHERE master_university_id = :uid ORDER BY chunk_id"
                    ),
                    {"uid": university_id},
                )
            ).all()
        tags_by_id = {row.chunk_id: row.detected_program_tags for row in rows}

        assert tags_by_id[url_empty_id] == []  # untouched -- still the original []
        assert tags_by_id[excel_empty_id] == ["MSc Data Science"]  # reclassified
    finally:
        await _cleanup_university(engine, university_id)


def test_backfill_target_empty_never_selects_non_excel_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_target_empty_excel_scoping_scenario(monkeypatch))


async def _report_resumability_scenario(monkeypatch: pytest.MonkeyPatch, report_path: Path) -> None:
    """A chunk_id already present in --report (regardless of what tags it
    landed on last time) must be excluded from selection on a resumed run --
    the real gap --target-empty has that the default IS-NULL mode doesn't,
    since a genuinely-empty reclassification looks identical to an
    untouched row in the university_chunks column itself."""
    settings = get_settings().model_copy(update={"pinecone_api_key": "pc-smoke"})
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id)
        stays_empty_id = await _seed_chunk(
            engine,
            university_id,
            "General overview content.",
            detected_program_tags=[],
            source_type="excel",
        )
        gets_tagged_id = await _seed_chunk(
            engine,
            university_id,
            "MSc Data Science entry requirements.",
            detected_program_tags=[],
            source_type="excel",
        )

        classify_calls: list[str] = []

        async def fake_classify(llm: object, chunk_text: str) -> list[str]:
            classify_calls.append(chunk_text)
            return ["MSc Data Science"] if "Data Science" in chunk_text else []

        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags.classify_chunk_programs_or_empty", fake_classify
        )
        monkeypatch.setattr(
            "scripts.backfill_chunk_program_tags._update_pinecone_metadata_sync", lambda *a: None
        )
        monkeypatch.setattr("scripts.backfill_chunk_program_tags.get_settings", lambda: settings)

        first = await run_backfill(
            limit=None,
            master_university_id=university_id,
            target_empty=True,
            report_path=str(report_path),
        )
        assert first["chunks_tagged"] == 2
        assert len(classify_calls) == 2

        report_entries = json.loads(report_path.read_text(encoding="utf-8"))
        assert {e["chunk_id"] for e in report_entries} == {stays_empty_id, gets_tagged_id}

        # both rows are STILL in the '{}' population in real Postgres --
        # stays_empty_id genuinely re-classified to [] again, gets_tagged_id
        # would have been re-tagged with real content if selected again.
        # A resumed run must skip both, even though one of them is
        # indistinguishable from "never touched" by column value alone.
        second = await run_backfill(
            limit=None,
            master_university_id=university_id,
            target_empty=True,
            report_path=str(report_path),
        )
        assert second["chunks_tagged"] == 0
        assert len(classify_calls) == 2  # unchanged -- no new real calls made
    finally:
        await _cleanup_university(engine, university_id)


def test_backfill_report_path_skips_already_processed_chunk_ids_on_resume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asyncio.run(_report_resumability_scenario(monkeypatch, tmp_path / "retag_report.json"))
