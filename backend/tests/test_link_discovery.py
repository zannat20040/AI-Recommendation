import asyncio
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.services.link_discovery import (
    SiteUnreachableOrEmptyError,
    discover_links,
    merge_round_robin,
    parse_search_keywords,
)
from app.services.link_staleness import probe_url_liveness
from app.services.whitelist import WhitelistEntry


def test_merge_round_robin_interleaves_batches_evenly() -> None:
    batches = [
        ["https://x.com/a1", "https://x.com/a2"],
        ["https://x.com/b1", "https://x.com/b2"],
        ["https://x.com/c1", "https://x.com/c2"],
    ]
    assert merge_round_robin(batches) == [
        "https://x.com/a1",
        "https://x.com/b1",
        "https://x.com/c1",
        "https://x.com/a2",
        "https://x.com/b2",
        "https://x.com/c2",
    ]


def test_merge_round_robin_redistributes_after_early_exhaustion() -> None:
    batches = [
        ["https://x.com/a1"],
        ["https://x.com/b1", "https://x.com/b2", "https://x.com/b3"],
    ]
    assert merge_round_robin(batches) == [
        "https://x.com/a1",
        "https://x.com/b1",
        "https://x.com/b2",
        "https://x.com/b3",
    ]


def test_merge_round_robin_skips_cross_batch_duplicates_without_losing_turns() -> None:
    batches = [
        ["https://x.com/shared", "https://x.com/a2"],
        ["http://x.com/shared/", "https://x.com/b2"],  # variant of an already-taken link
    ]
    # batch 2's duplicate is skipped and its turn goes to its next fresh link
    assert merge_round_robin(batches) == [
        "https://x.com/shared",
        "https://x.com/b2",
        "https://x.com/a2",
    ]


def test_parse_search_keywords_splits_and_trims() -> None:
    assert parse_search_keywords("fees, accommodation , admissions") == [
        "fees",
        "accommodation",
        "admissions",
    ]


def test_parse_search_keywords_handles_empty_input() -> None:
    assert parse_search_keywords(None) == []
    assert parse_search_keywords("") == []
    assert parse_search_keywords(" , ,, ") == []


def test_parse_search_keywords_dedupes_case_insensitively() -> None:
    assert parse_search_keywords("Fees, fees, FEES, housing") == ["Fees", "housing"]


def test_parse_search_keywords_allows_exactly_five() -> None:
    assert len(parse_search_keywords("a, b, c, d, e")) == 5


def test_parse_search_keywords_rejects_more_than_five() -> None:
    with pytest.raises(ValueError, match="at most 5 comma-separated keywords, got 6"):
        parse_search_keywords("a, b, c, d, e, f")


def test_parse_search_keywords_counts_after_cleanup_not_raw_segments() -> None:
    # 7 raw segments, but blanks and duplicates collapse to 5 -> allowed
    assert parse_search_keywords("a,, b, B, c, d, e") == ["a", "b", "c", "d", "e"]


def test_discover_links_tags_dedupes_and_flags_whitelisted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_fetch(settings: Settings, site_url: str, limit: int) -> list[str]:
        return [
            "http://x.ac.uk/tuition-fees/",
            "https://x.ac.uk/tuition-fees?utm=nav",  # same page, must collapse
            "https://x.ac.uk/accommodation",
            "https://x.ac.uk/about/history",
        ]

    async def fake_whitelisted(engine: object, university_id: str) -> set[str]:
        return {"x.ac.uk/accommodation"}

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.link_discovery.fetch_site_links", fake_fetch)
    monkeypatch.setattr("app.services.whitelist.get_normalized_whitelist", fake_whitelisted)
    _patch_active_entries(monkeypatch, [])

    links = asyncio.run(
        discover_links(None, Settings(), "uni-x", "https://x.ac.uk", limit=100)  # type: ignore[arg-type]
    ).links

    assert [link.normalized_url for link in links] == [
        "x.ac.uk/tuition-fees",
        "x.ac.uk/accommodation",
        "x.ac.uk/about/history",
    ]
    assert links[0].suggested_data_type == "tuition_fees"
    assert links[1].suggested_data_type == "accommodation"
    assert links[1].already_whitelisted is True
    assert links[2].suggested_data_type is None
    assert links[2].already_whitelisted is False


@pytest.mark.parametrize(
    "firecrawl_links",
    [
        ["https://not-a-real-site.com"],  # Firecrawl echoes the seed even for dead domains
        ["http://not-a-real-site.com/"],  # normalized-equal variant of the seed
        [],  # nothing at all
    ],
)
def test_discover_links_seed_only_result_means_site_unreachable_or_empty(
    monkeypatch: pytest.MonkeyPatch, firecrawl_links: list[str]
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_fetch(settings: Settings, site_url: str, limit: int) -> list[str]:
        return firecrawl_links

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.link_discovery.fetch_site_links", fake_fetch)

    with pytest.raises(SiteUnreachableOrEmptyError, match="unreachable, empty, or the URL"):
        asyncio.run(
            discover_links(None, Settings(), "uni-x", "https://not-a-real-site.com", limit=100)  # type: ignore[arg-type]
        )


def test_discover_links_oversamples_fetch_and_caps_final_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch_limits: list[int] = []

    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_fetch(settings: Settings, site_url: str, limit: int) -> list[str]:
        fetch_limits.append(limit)
        return [
            "https://x.ac.uk/tuition-fees/",
            "https://x.ac.uk/tuition-fees",  # dup, collapses
            "https://x.ac.uk/accommodation",
            "https://x.ac.uk/about/history",
        ]

    async def fake_whitelisted(engine: object, university_id: str) -> set[str]:
        return set()

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.link_discovery.fetch_site_links", fake_fetch)
    monkeypatch.setattr("app.services.whitelist.get_normalized_whitelist", fake_whitelisted)
    _patch_active_entries(monkeypatch, [])

    links = asyncio.run(
        discover_links(None, Settings(), "uni-x", "https://x.ac.uk", limit=2)  # type: ignore[arg-type]
    ).links

    # fetched 2x the requested limit, but the deduped response is capped at 2
    assert fetch_limits == [4]
    assert [link.normalized_url for link in links] == [
        "x.ac.uk/tuition-fees",
        "x.ac.uk/accommodation",
    ]


def test_discover_links_redistributes_slots_when_a_keyword_runs_dry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    per_keyword = {
        "fees": ["https://x.ac.uk/fees"],
        "housing": [
            "https://x.ac.uk/housing/halls",
            "https://x.ac.uk/housing/private",
            "https://x.ac.uk/housing/costs",
            "https://x.ac.uk/housing/faq",
        ],
    }

    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_fetch(
        settings: Settings, site_url: str, limit: int, search: str | None = None
    ) -> list[str]:
        assert search is not None
        return per_keyword[search]

    async def fake_whitelisted(engine: object, university_id: str) -> set[str]:
        return set()

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.link_discovery.fetch_site_links", fake_fetch)
    monkeypatch.setattr("app.services.whitelist.get_normalized_whitelist", fake_whitelisted)
    _patch_active_entries(monkeypatch, [])

    result = asyncio.run(
        discover_links(
            None,  # type: ignore[arg-type]
            Settings(),
            "uni-x",
            "https://x.ac.uk",
            limit=4,
            search="fees, housing",
        )
    )

    # "fees" has one result; its unused slots go to "housing" and the
    # response still fills the requested limit of 4
    assert [link.normalized_url for link in result.links] == [
        "x.ac.uk/fees",
        "x.ac.uk/housing/halls",
        "x.ac.uk/housing/private",
        "x.ac.uk/housing/costs",
    ]


def _patch_active_entries(monkeypatch: pytest.MonkeyPatch, entries: list[WhitelistEntry]) -> None:
    async def fake_entries(engine: object, university_id: str) -> list[WhitelistEntry]:
        return entries

    monkeypatch.setattr("app.services.whitelist.get_active_whitelist_entries", fake_entries)


def test_discover_flags_only_probe_confirmed_stale_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_fetch(settings: Settings, site_url: str, limit: int) -> list[str]:
        # NOTE: neither whitelisted URL appears in the scan — with probe-based
        # detection that alone must flag nothing
        return ["https://x.ac.uk/tuition-fees"]

    async def fake_whitelisted(engine: object, university_id: str) -> set[str]:
        return {"x.ac.uk/old-fees-page", "x.ac.uk/about/history"}

    async def fake_probe(client: Any, url: str) -> str | None:
        return "HTTP 404" if url == "https://x.ac.uk/old-fees-page" else None

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.link_discovery.fetch_site_links", fake_fetch)
    monkeypatch.setattr("app.services.whitelist.get_normalized_whitelist", fake_whitelisted)
    monkeypatch.setattr("app.services.link_staleness.probe_url_liveness", fake_probe)
    _patch_active_entries(
        monkeypatch,
        [
            WhitelistEntry(
                id=7, url="https://x.ac.uk/old-fees-page", normalized_url="x.ac.uk/old-fees-page"
            ),
            # absent from the scan but the probe says it is alive -> NOT stale
            WhitelistEntry(
                id=9, url="https://x.ac.uk/about/history", normalized_url="x.ac.uk/about/history"
            ),
        ],
    )

    result = asyncio.run(
        discover_links(None, Settings(), "uni-x", "https://x.ac.uk", limit=2)  # type: ignore[arg-type]
    )

    assert [(stale.id, stale.reason) for stale in result.stale_whitelisted] == [(7, "HTTP 404")]


def test_keyword_scans_also_probe_for_stale_links(monkeypatch: pytest.MonkeyPatch) -> None:
    # probing is direct evidence, so it runs for keyword-filtered scans too
    # (the old absence-based detection had to be disabled for them)
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_fetch(
        settings: Settings, site_url: str, limit: int, search: str | None = None
    ) -> list[str]:
        return ["https://x.ac.uk/fees", "https://x.ac.uk/costs"]

    async def fake_whitelisted(engine: object, university_id: str) -> set[str]:
        return {"x.ac.uk/dead-page"}

    async def fake_probe(client: Any, url: str) -> str | None:
        return "HTTP 410"

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.link_discovery.fetch_site_links", fake_fetch)
    monkeypatch.setattr("app.services.whitelist.get_normalized_whitelist", fake_whitelisted)
    monkeypatch.setattr("app.services.link_staleness.probe_url_liveness", fake_probe)
    _patch_active_entries(
        monkeypatch,
        [WhitelistEntry(id=4, url="https://x.ac.uk/dead-page", normalized_url="x.ac.uk/dead-page")],
    )

    result = asyncio.run(
        discover_links(
            None,  # type: ignore[arg-type]
            Settings(),
            "uni-x",
            "https://x.ac.uk",
            limit=10,
            search="fees",
        )
    )

    assert [stale.reason for stale in result.stale_whitelisted] == ["HTTP 410"]


# ── probe_url_liveness classification (real httpx against MockTransport) ──


def _probe(handler: Any) -> str | None:
    async def run() -> str | None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await probe_url_liveness(client, "https://x.ac.uk/page")

    return asyncio.run(run())


def test_probe_alive_on_200() -> None:
    assert _probe(lambda request: httpx.Response(200)) is None


@pytest.mark.parametrize("status", [404, 410])
def test_probe_stale_on_gone_statuses(status: int) -> None:
    assert _probe(lambda request: httpx.Response(status)) == f"HTTP {status}"


@pytest.mark.parametrize("status", [403, 429, 500, 503])
def test_probe_never_marks_stale_on_blocks_or_hiccups(status: int) -> None:
    # bot walls and server errors are not evidence the page is gone
    assert _probe(lambda request: httpx.Response(status)) is None


def test_probe_falls_back_to_get_when_head_rejected() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(405 if request.method == "HEAD" else 200)

    assert _probe(handler) is None
    assert methods == ["HEAD", "GET"]


def test_probe_stale_on_repeated_connection_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    reason = _probe(handler)
    assert reason is not None and reason.startswith("unreachable:")


def test_probe_alive_when_retry_after_connect_error_answers() -> None:
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ConnectError("blip")
        return httpx.Response(200)

    assert _probe(handler) is None


def test_probe_alive_on_read_timeout() -> None:
    # slow is not gone
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow")

    assert _probe(handler) is None
