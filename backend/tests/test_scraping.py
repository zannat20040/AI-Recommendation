"""Orchestration tests for the scrape pipeline — all boundaries monkeypatched."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.services import scraping
from app.services.llm import LLMRateLimitError, StructuredLLM
from app.services.metadata_delta import ExtractedUniversityMetadata
from app.services.scraping import (
    FIRECRAWL_RETRY_WAITS_SECONDS,
    ChunkSource,
    ScrapeError,
    ScrapeNotConfiguredError,
    ScrapeReport,
    StagedChunk,
    fetch_page_markdown,
    insert_staging_chunks,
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
    pdf_sections: list[ChunkSource] | None = None,
    upsert_fails: bool = False,
    extracted: ExtractedUniversityMetadata | None = None,
    extract_raises: Exception | None = None,
    page_failures: dict[str, Exception] | None = None,
) -> dict[str, Any]:
    calls: dict[str, Any] = {"orphaned": [], "staged_delta": None, "upserted": []}

    async def fake_current(engine: object, university_id: str) -> dict[str, Any]:
        return dict(CURRENT)

    async def fake_whitelist(
        engine: object, university_id: str, url_ids: list[int] | None = None
    ) -> list[str]:
        calls["whitelist_url_ids"] = url_ids
        return urls

    async def fake_pdf_sections(
        engine: object, university_id: str, section_ids: list[int] | None = None
    ) -> list[ChunkSource]:
        calls["pdf_section_ids"] = section_ids
        return list(pdf_sections or [])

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
        engine: object,
        university_id: str,
        sources: list[ChunkSource],
        replace_whole_batch: bool = True,
    ) -> tuple[list[StagedChunk], int]:
        calls["insert_sources"] = sources
        calls["replace_whole_batch"] = replace_whole_batch
        staged = [
            StagedChunk(
                chunk_id=i + 1,
                source_type=source.source_type,
                source_url=source.source_url,
                pdf_id=source.pdf_id,
                pdf_section_id=source.pdf_section_id,
                data_type=source.data_type,
                raw_chunked_data=source.content,
            )
            for i, source in enumerate(sources)
        ]
        return staged, 7  # pretend a previous 7-chunk batch was superseded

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
    ) -> list[int]:
        calls["staged_delta"] = delta
        calls["model_used"] = model_used
        calls["store_error"] = error
        return [42]

    monkeypatch.setattr("app.services.scraping.get_current_metadata", fake_current)
    monkeypatch.setattr("app.services.scraping.get_active_whitelist_urls", fake_whitelist)
    monkeypatch.setattr("app.services.scraping.get_selected_pdf_sections", fake_pdf_sections)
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
    assert report.chunks_superseded == 7  # the previous batch's replacement is reported
    assert report.pinecone_upserted is True
    assert calls["upserted"] == [1, 2]
    # delta stored separately, never applied to the live row
    assert report.delta_fields == ["average_tuition_fee_annual_gbp"]
    assert report.staged_delta_ids == [42]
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
    assert report.staged_delta_ids == []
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


def test_run_scrape_with_no_sources_is_a_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_pipeline(monkeypatch, urls=[], pdf_sections=[])

    report = _run()

    assert report.pages_scraped == 0
    assert report.chunks_created == 0
    assert report.staged_delta_ids == []


_PDF_SECTION = ChunkSource(
    source_type="pdf",
    content="TUITION FEES\n\nPostgraduate courses cost 17,500 GBP per year.",
    data_type="tuition_fees",
    pdf_id="pdf-abc123",
    pdf_section_id=7,
)


def test_run_scrape_chunks_pdf_sections_alongside_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_pipeline(monkeypatch, urls=list(PAGES), pdf_sections=[_PDF_SECTION])

    report = _run()

    assert report.pages_scraped == 2
    assert report.pdf_sections_chunked == 1
    assert report.chunks_created == 3
    assert [s.source_type for s in calls["insert_sources"]] == ["url", "url", "pdf"]
    pdf_source = calls["insert_sources"][2]
    assert pdf_source.pdf_id == "pdf-abc123"
    assert pdf_source.pdf_section_id == 7
    assert pdf_source.source_url is None
    # pdf section content feeds the delta check alongside the pages
    assert "17,500 GBP" in calls["extract_content"]
    assert "15,000 GBP" in calls["extract_content"]


def test_run_scrape_with_only_pdf_sections_needs_no_firecrawl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_pipeline(monkeypatch, urls=[], pdf_sections=[_PDF_SECTION])

    report = _run()

    assert report.pages_scraped == 0
    assert report.pdf_sections_chunked == 1
    assert report.chunks_created == 1
    assert [s.source_type for s in calls["insert_sources"]] == ["pdf"]


def test_full_scrape_replaces_the_whole_staging_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_pipeline(monkeypatch, urls=list(PAGES))

    _run()

    assert calls["whitelist_url_ids"] is None  # no filter: every active source
    assert calls["replace_whole_batch"] is True


def test_selective_scrape_filters_sources_and_partial_supersedes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_pipeline(monkeypatch, urls=["https://x.ac.uk/fees"], pdf_sections=[_PDF_SECTION])

    report = asyncio.run(
        run_scrape(None, Settings(), "uni-x", url_ids=[15], section_ids=[7])  # type: ignore[arg-type]
    )

    assert calls["whitelist_url_ids"] == [15]
    assert calls["pdf_section_ids"] == [7]
    # only the re-scraped sources' staging chunks may be superseded
    assert calls["replace_whole_batch"] is False
    assert report.pages_scraped == 1
    assert report.pdf_sections_chunked == 1


def test_selective_scrape_with_only_url_ids_never_touches_pdf_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_pipeline(monkeypatch, urls=["https://x.ac.uk/fees"], pdf_sections=[_PDF_SECTION])

    report = asyncio.run(
        run_scrape(None, Settings(), "uni-x", url_ids=[15])  # type: ignore[arg-type]
    )

    assert "pdf_section_ids" not in calls  # the section query never even runs
    assert report.pdf_sections_chunked == 0
    assert [s.source_type for s in calls["insert_sources"]] == ["url"]


# ── insert_staging_chunks: whole-batch vs per-source supersede (real SQL selection) ──


class _InsertResult:
    def __init__(self, rowcount: int = 0, chunk_id: int = 0) -> None:
        self.rowcount = rowcount
        self._chunk_id = chunk_id

    def one(self) -> SimpleNamespace:
        return SimpleNamespace(chunk_id=self._chunk_id)


class _InsertFakeEngine:
    def __init__(self) -> None:
        self.executed: list[tuple[Any, dict[str, Any]]] = []
        self._next_chunk_id = 0

    @asynccontextmanager
    async def begin(self) -> Any:
        engine = self

        class _Conn:
            async def execute(self, stmt: Any, params: dict[str, Any]) -> _InsertResult:
                engine.executed.append((stmt, params))
                if stmt is scraping._SUPERSEDE_PREVIOUS_STAGING:
                    return _InsertResult(rowcount=9)
                if stmt is scraping._SUPERSEDE_STAGING_FOR_URLS:
                    return _InsertResult(rowcount=2)
                if stmt is scraping._SUPERSEDE_STAGING_FOR_SECTIONS:
                    return _InsertResult(rowcount=1)
                engine._next_chunk_id += 1
                return _InsertResult(chunk_id=engine._next_chunk_id)

        yield _Conn()


_URL_SOURCE = ChunkSource(
    source_type="url", content="15,000 GBP", source_url="https://x.ac.uk/fees"
)


def test_insert_full_scrape_supersedes_whole_batch() -> None:
    engine = _InsertFakeEngine()

    _, superseded = asyncio.run(
        insert_staging_chunks(engine, "uni-x", [_URL_SOURCE], replace_whole_batch=True)  # type: ignore[arg-type]
    )

    assert superseded == 9
    executed = [stmt for stmt, _ in engine.executed]
    assert scraping._SUPERSEDE_PREVIOUS_STAGING in executed
    assert scraping._SUPERSEDE_STAGING_FOR_URLS not in executed


def test_insert_selective_scrape_supersedes_only_its_sources() -> None:
    engine = _InsertFakeEngine()

    _, superseded = asyncio.run(
        insert_staging_chunks(
            engine,  # type: ignore[arg-type]
            "uni-x",
            [_URL_SOURCE, _PDF_SECTION],
            replace_whole_batch=False,
        )
    )

    assert superseded == 3  # 2 url chunks + 1 section chunk, never the whole batch
    by_stmt = dict(engine.executed)
    assert scraping._SUPERSEDE_PREVIOUS_STAGING not in by_stmt
    assert by_stmt[scraping._SUPERSEDE_STAGING_FOR_URLS]["urls"] == ["https://x.ac.uk/fees"]
    assert by_stmt[scraping._SUPERSEDE_STAGING_FOR_SECTIONS]["section_ids"] == [7]


def test_insert_selective_scrape_with_urls_only_skips_section_statement() -> None:
    engine = _InsertFakeEngine()

    _, superseded = asyncio.run(
        insert_staging_chunks(engine, "uni-x", [_URL_SOURCE], replace_whole_batch=False)  # type: ignore[arg-type]
    )

    assert superseded == 2
    executed = [stmt for stmt, _ in engine.executed]
    assert scraping._SUPERSEDE_STAGING_FOR_SECTIONS not in executed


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
    assert report.staged_delta_ids == []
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
    assert report.staged_delta_ids == [42]
    assert calls["staged_delta"] == {}
    assert calls["store_error"] == report.delta_check_error
    # the staged chunks from the scrape survive for the retry
    assert report.chunks_created == 2
    assert report.pinecone_upserted is True


def test_insert_staging_chunks_supersedes_previous_batch_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old batch is retired and the new one inserted in ONE transaction."""
    log: list[str] = []

    class _Result:
        def __init__(self, rowcount: int = 0, chunk_id: int = 0) -> None:
            self.rowcount = rowcount
            self._chunk_id = chunk_id

        def one(self) -> SimpleNamespace:
            return SimpleNamespace(chunk_id=self._chunk_id)

    class _Conn:
        async def execute(self, stmt: Any, params: dict[str, Any]) -> _Result:
            if stmt is scraping._SUPERSEDE_PREVIOUS_STAGING:
                log.append("supersede")
                assert params == {"master_university_id": "uni-x"}
                return _Result(rowcount=3)
            log.append("insert")
            return _Result(chunk_id=len(log))

    class _Engine:
        @asynccontextmanager
        async def begin(self) -> Any:
            yield _Conn()

    source = ChunkSource(
        source_type="url",
        content="Tuition is 15,000 GBP per year for international students.",
        source_url="https://x.ac.uk/fees",
    )

    staged, superseded = asyncio.run(
        scraping.insert_staging_chunks(_Engine(), "uni-x", [source])  # type: ignore[arg-type]
    )

    assert superseded == 3
    assert log[0] == "supersede"  # previous batch retired before the new one lands
    assert log[1:] == ["insert"]
    assert len(staged) == 1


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


def _patch_fake_pinecone(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {"embed": [], "upsert": [], "vectors": []}

    class _FakeInference:
        def embed(self, model: str, inputs: list[str], parameters: dict) -> list[Any]:
            calls["embed"].append(len(inputs))
            return [SimpleNamespace(values=[0.0]) for _ in inputs]

    class _FakeIndex:
        def upsert(self, vectors: list[dict]) -> None:
            calls["upsert"].append(len(vectors))
            calls["vectors"].extend(vectors)

    class _FakePinecone:
        def __init__(self, api_key: str) -> None:
            self.inference = _FakeInference()

        def Index(self, name: str) -> _FakeIndex:  # noqa: N802 - Pinecone SDK method name
            return _FakeIndex()

    monkeypatch.setattr("app.services.scraping.Pinecone", _FakePinecone)
    return calls


def test_upsert_embeddings_batches_at_pinecone_input_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_fake_pinecone(monkeypatch)
    chunks = [
        StagedChunk(chunk_id=i, source_url="https://x.ac.uk", data_type=None, raw_chunked_data="x")
        for i in range(132)  # the live Greenwich run's chunk count, above the 96 limit
    ]

    asyncio.run(upsert_chunk_embeddings(Settings(pinecone_api_key="pc-test"), "uni-x", chunks))

    assert calls["embed"] == [96, 36]
    assert calls["upsert"] == [96, 36]


def test_upsert_embeddings_metadata_branches_on_source_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_fake_pinecone(monkeypatch)
    chunks = [
        StagedChunk(
            chunk_id=1,
            source_type="url",
            source_url="https://x.ac.uk/fees",
            data_type="tuition_fees",
            raw_chunked_data="15,000 GBP",
        ),
        StagedChunk(
            chunk_id=2,
            source_type="pdf",
            pdf_id="pdf-abc123",
            pdf_section_id=7,
            data_type=None,
            raw_chunked_data="17,500 GBP",
        ),
    ]

    asyncio.run(upsert_chunk_embeddings(Settings(pinecone_api_key="pc-test"), "uni-x", chunks))

    url_metadata = calls["vectors"][0]["metadata"]
    assert url_metadata["source_type"] == "url"
    assert url_metadata["source_url"] == "https://x.ac.uk/fees"
    assert "pdf_id" not in url_metadata
    pdf_metadata = calls["vectors"][1]["metadata"]
    assert pdf_metadata["source_type"] == "pdf"
    assert pdf_metadata["pdf_id"] == "pdf-abc123"
    assert "source_url" not in pdf_metadata
    # metadata values must never be null — untagged chunks carry ""
    assert pdf_metadata["data_type"] == ""
    assert calls["vectors"][0]["id"] == "1"  # chunk_id reused as the vector id
