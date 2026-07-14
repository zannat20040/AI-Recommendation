"""Orchestration tests for the scrape pipeline — all boundaries monkeypatched."""

import asyncio
from typing import Any

import pytest

from app.core.config import Settings
from app.services.llm import StructuredLLM
from app.services.metadata_delta import ExtractedUniversityMetadata
from app.services.scraping import ScrapeReport, StagedChunk, run_scrape


class _FakeLLM:
    model = "fake-model"

    async def generate_structured(self, **kwargs: Any) -> Any:
        raise AssertionError("run_scrape must go through metadata_delta.extract_metadata")


CURRENT = {"min_ielts_required": 6.0, "average_tuition_fee_annual_gbp": 14000}

PAGES = {
    "https://x.ac.uk/fees": "Tuition is 15,000 GBP per year.",
    "https://x.ac.uk/accommodation": "Halls cost 6,000 GBP per year.",
}


def _patch_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    *,
    urls: list[str],
    upsert_fails: bool = False,
    extracted: ExtractedUniversityMetadata | None = None,
) -> dict[str, Any]:
    calls: dict[str, Any] = {"orphaned": [], "staged_delta": None, "upserted": []}

    async def fake_current(engine: object, university_id: str) -> dict[str, Any]:
        return dict(CURRENT)

    async def fake_whitelist(engine: object, university_id: str) -> list[str]:
        return urls

    async def fake_fetch(settings: Settings, url: str) -> str:
        return PAGES[url]

    async def fake_insert(
        engine: object, university_id: str, pages: list[tuple[str, str]]
    ) -> list[StagedChunk]:
        return [
            StagedChunk(chunk_id=i + 1, source_url=url, data_type=None, raw_chunked_data=markdown)
            for i, (url, markdown) in enumerate(pages)
        ]

    async def fake_upsert(
        settings: Settings, university_id: str, chunks: list[StagedChunk]
    ) -> None:
        if upsert_fails:
            raise RuntimeError("pinecone down")
        calls["upserted"] = [c.chunk_id for c in chunks]

    async def fake_orphan(engine: object, chunk_ids: list[int]) -> None:
        calls["orphaned"] = chunk_ids

    def fake_get_llm(settings: Settings) -> StructuredLLM:
        return _FakeLLM()

    async def fake_extract(
        llm: StructuredLLM, current: dict[str, Any], content: str
    ) -> ExtractedUniversityMetadata:
        calls["extract_content"] = content
        calls["extract_llm"] = llm
        return extracted or ExtractedUniversityMetadata()

    async def fake_store(
        engine: object, university_id: str, delta: dict[str, Any], model_used: str
    ) -> int:
        calls["staged_delta"] = delta
        calls["model_used"] = model_used
        return 42

    monkeypatch.setattr("app.services.scraping.get_current_metadata", fake_current)
    monkeypatch.setattr("app.services.scraping.get_active_whitelist_urls", fake_whitelist)
    monkeypatch.setattr("app.services.scraping.fetch_page_markdown", fake_fetch)
    monkeypatch.setattr("app.services.scraping.insert_staging_chunks", fake_insert)
    monkeypatch.setattr("app.services.scraping.upsert_chunk_embeddings", fake_upsert)
    monkeypatch.setattr("app.services.scraping.mark_chunks_orphaned", fake_orphan)
    monkeypatch.setattr("app.services.scraping.get_structured_llm", fake_get_llm)
    monkeypatch.setattr("app.services.metadata_delta.extract_metadata", fake_extract)
    monkeypatch.setattr("app.services.metadata_delta.store_staged_delta", fake_store)
    return calls


def _run() -> ScrapeReport:
    return asyncio.run(run_scrape(None, Settings(), "uni-x"))  # type: ignore[arg-type]


def test_run_scrape_stages_chunks_and_delta(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_pipeline(
        monkeypatch,
        urls=list(PAGES),
        extracted=ExtractedUniversityMetadata(average_tuition_fee_annual_gbp=15000),
    )

    report = _run()

    assert report.pages_scraped == 2
    assert report.chunks_created == 2
    assert report.pinecone_upserted is True
    assert calls["upserted"] == [1, 2]
    # delta stored separately, never applied to the live row
    assert report.delta_fields == ["average_tuition_fee_annual_gbp"]
    assert report.staged_delta_id == 42
    assert calls["staged_delta"] == {
        "average_tuition_fee_annual_gbp": {"current": 14000, "proposed": 15000}
    }
    # model_used records the provider-selected model, not a hardcoded setting
    assert calls["model_used"] == "fake-model"
    assert isinstance(calls["extract_llm"], _FakeLLM)
    # both scraped pages feed the delta-check call
    assert "15,000 GBP" in calls["extract_content"]
    assert "6,000 GBP" in calls["extract_content"]


def test_run_scrape_with_no_delta_stores_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_pipeline(monkeypatch, urls=list(PAGES))

    report = _run()

    assert report.delta_fields == []
    assert report.staged_delta_id is None
    assert calls["staged_delta"] is None


def test_run_scrape_marks_chunks_orphaned_when_pinecone_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_pipeline(monkeypatch, urls=list(PAGES), upsert_fails=True)

    report = _run()

    # the staged chunks survive; they're flagged for re-sync, not deleted
    assert report.pinecone_upserted is False
    assert report.chunks_created == 2
    assert calls["orphaned"] == [1, 2]


def test_run_scrape_with_empty_whitelist_is_a_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_pipeline(monkeypatch, urls=[])

    report = _run()

    assert report.pages_scraped == 0
    assert report.chunks_created == 0
    assert report.staged_delta_id is None
