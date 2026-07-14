"""Orchestration tests for the scrape pipeline — all boundaries monkeypatched."""

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.services.llm import LLMRateLimitError, StructuredLLM
from app.services.metadata_delta import ExtractedUniversityMetadata
from app.services.scraping import (
    FIRECRAWL_RETRY_WAITS_SECONDS,
    ScrapeError,
    ScrapeNotConfiguredError,
    ScrapeReport,
    StagedChunk,
    fetch_page_markdown,
    run_scrape,
    upsert_chunk_embeddings,
)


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
    extract_raises: Exception | None = None,
    page_failures: dict[str, Exception] | None = None,
) -> dict[str, Any]:
    calls: dict[str, Any] = {"orphaned": [], "staged_delta": None, "upserted": []}

    async def fake_current(engine: object, university_id: str) -> dict[str, Any]:
        return dict(CURRENT)

    async def fake_whitelist(engine: object, university_id: str) -> list[str]:
        return urls

    async def fake_fetch(settings: Settings, url: str) -> str:
        if page_failures and url in page_failures:
            raise page_failures[url]
        return PAGES[url]

    async def fake_record_outcomes(
        engine: object, university_id: str, succeeded_urls: list[str], failed: dict[str, str]
    ) -> None:
        calls["outcomes_cleared"] = succeeded_urls
        calls["outcomes_failed"] = failed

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
        if extract_raises is not None:
            raise extract_raises
        return extracted or ExtractedUniversityMetadata()

    async def fake_store(
        engine: object,
        university_id: str,
        delta: dict[str, Any],
        model_used: str,
        error: str | None = None,
    ) -> int:
        calls["staged_delta"] = delta
        calls["model_used"] = model_used
        calls["store_error"] = error
        return 42

    monkeypatch.setattr("app.services.scraping.get_current_metadata", fake_current)
    monkeypatch.setattr("app.services.scraping.get_active_whitelist_urls", fake_whitelist)
    monkeypatch.setattr("app.services.scraping.fetch_page_markdown", fake_fetch)
    monkeypatch.setattr("app.services.scraping.record_page_outcomes", fake_record_outcomes)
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


def test_run_scrape_isolates_a_failing_page(monkeypatch: pytest.MonkeyPatch) -> None:
    bad_url = "https://x.ac.uk/accommodation"
    calls = _patch_pipeline(
        monkeypatch,
        urls=list(PAGES),
        page_failures={bad_url: ScrapeError(f"Firecrawl scrape failed for {bad_url}: 404")},
        extracted=ExtractedUniversityMetadata(average_tuition_fee_annual_gbp=15000),
    )

    report = _run()  # must NOT raise — the good page proceeds normally

    assert report.pages_scraped == 1
    assert report.pages_failed == 1
    assert report.failed_urls == [bad_url]
    # the failure is recorded as retry-needed, the success clears its marker
    assert calls["outcomes_cleared"] == ["https://x.ac.uk/fees"]
    assert list(calls["outcomes_failed"]) == [bad_url]
    assert "404" in calls["outcomes_failed"][bad_url]
    # chunks and delta come from the good page only
    assert report.chunks_created == 1
    assert "15,000 GBP" in calls["extract_content"]
    assert "6,000 GBP" not in calls["extract_content"]
    assert report.delta_fields == ["average_tuition_fee_annual_gbp"]


def test_run_scrape_with_all_pages_failing_skips_chunks_and_delta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_pipeline(
        monkeypatch,
        urls=list(PAGES),
        page_failures={url: ScrapeError("boom") for url in PAGES},
    )

    report = _run()

    assert report.pages_scraped == 0
    assert report.pages_failed == 2
    assert report.failed_urls == sorted(PAGES)
    assert report.chunks_created == 0
    assert report.staged_delta_id is None
    assert "extract_content" not in calls  # no content -> the LLM is never called
    assert calls["outcomes_cleared"] == []


def test_run_scrape_still_raises_when_firecrawl_is_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a missing API key is a task-level failure, not a page-level one
    _patch_pipeline(
        monkeypatch,
        urls=list(PAGES),
        page_failures={url: ScrapeNotConfiguredError("FIRECRAWL_API_KEY") for url in PAGES},
    )

    with pytest.raises(ScrapeNotConfiguredError):
        _run()


def test_run_scrape_survives_llm_rate_limit_and_marks_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_pipeline(
        monkeypatch,
        urls=list(PAGES),
        extract_raises=LLMRateLimitError("gemini rate limited (429): quota exceeded"),
    )

    report = _run()  # must NOT raise — the task finishes with the failure recorded

    assert report.delta_check_error is not None
    assert "429" in report.delta_check_error
    assert report.delta_fields == []
    # the failure is stored durably, not silently dropped
    assert report.staged_delta_id == 42
    assert calls["staged_delta"] == {}
    assert calls["store_error"] == report.delta_check_error
    # the staged chunks from the scrape survive for the retry
    assert report.chunks_created == 2
    assert report.pinecone_upserted is True


def _patch_firecrawl(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> tuple[dict[str, int], list[float]]:
    attempts = {"n": 0}
    waits: list[float] = []

    def counting_handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        return handler(attempts["n"])

    real_client = httpx.AsyncClient

    def client_factory(**kwargs: Any) -> httpx.AsyncClient:
        return real_client(transport=httpx.MockTransport(counting_handler), **kwargs)

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr("app.services.scraping.httpx.AsyncClient", client_factory)
    monkeypatch.setattr("app.services.scraping.asyncio.sleep", fake_sleep)
    return attempts, waits


def _firecrawl_settings() -> Settings:
    return Settings(firecrawl_api_key="fc-test")


def test_fetch_page_markdown_retries_transient_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(attempt: int) -> httpx.Response:
        if attempt < 3:
            return httpx.Response(408)
        return httpx.Response(200, json={"data": {"markdown": "# Fees"}})

    attempts, waits = _patch_firecrawl(monkeypatch, handler)

    markdown = asyncio.run(fetch_page_markdown(_firecrawl_settings(), "https://x.ac.uk/fees"))

    assert markdown == "# Fees"
    assert attempts["n"] == 3
    assert waits == list(FIRECRAWL_RETRY_WAITS_SECONDS)


def test_fetch_page_markdown_fails_fast_on_permanent_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts, waits = _patch_firecrawl(monkeypatch, lambda attempt: httpx.Response(403))

    with pytest.raises(ScrapeError, match="403"):
        asyncio.run(fetch_page_markdown(_firecrawl_settings(), "https://x.ac.uk/fees"))

    assert attempts["n"] == 1
    assert waits == []


def test_fetch_page_markdown_gives_up_after_transient_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts, _ = _patch_firecrawl(monkeypatch, lambda attempt: httpx.Response(503))

    with pytest.raises(ScrapeError, match="503"):
        asyncio.run(fetch_page_markdown(_firecrawl_settings(), "https://x.ac.uk/fees"))

    assert attempts["n"] == len(FIRECRAWL_RETRY_WAITS_SECONDS) + 1


def test_upsert_embeddings_batches_at_pinecone_input_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, list[int]] = {"embed": [], "upsert": []}

    class _FakeInference:
        def embed(self, model: str, inputs: list[str], parameters: dict) -> list[Any]:
            calls["embed"].append(len(inputs))
            return [SimpleNamespace(values=[0.0]) for _ in inputs]

    class _FakeIndex:
        def upsert(self, vectors: list[dict]) -> None:
            calls["upsert"].append(len(vectors))

    class _FakePinecone:
        def __init__(self, api_key: str) -> None:
            self.inference = _FakeInference()

        def Index(self, name: str) -> _FakeIndex:  # noqa: N802 - Pinecone SDK method name
            return _FakeIndex()

    monkeypatch.setattr("app.services.scraping.Pinecone", _FakePinecone)
    chunks = [
        StagedChunk(chunk_id=i, source_url="https://x.ac.uk", data_type=None, raw_chunked_data="x")
        for i in range(132)  # the live Greenwich run's chunk count, above the 96 limit
    ]

    asyncio.run(upsert_chunk_embeddings(Settings(pinecone_api_key="pc-test"), "uni-x", chunks))

    assert calls["embed"] == [96, 36]
    assert calls["upsert"] == [96, 36]
