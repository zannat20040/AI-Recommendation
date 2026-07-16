import asyncio
from typing import Any

import pytest

from app.core.config import Settings
from app.services.link_discovery import (
    SiteUnreachableOrEmptyError,
    discover_links,
    merge_round_robin,
    parse_search_keywords,
)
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


def test_unfiltered_scan_flags_stale_whitelisted_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_fetch(settings: Settings, site_url: str, limit: int) -> list[str]:
        return [
            "https://x.ac.uk/tuition-fees",
            "https://x.ac.uk/accommodation",
            "https://x.ac.uk/about/history",
        ]

    async def fake_whitelisted(engine: object, university_id: str) -> set[str]:
        return {"x.ac.uk/tuition-fees", "x.ac.uk/old-fees-page", "x.ac.uk/about/history"}

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.link_discovery.fetch_site_links", fake_fetch)
    monkeypatch.setattr("app.services.whitelist.get_normalized_whitelist", fake_whitelisted)
    _patch_active_entries(
        monkeypatch,
        [
            WhitelistEntry(
                id=3, url="https://x.ac.uk/tuition-fees", normalized_url="x.ac.uk/tuition-fees"
            ),
            WhitelistEntry(
                id=7, url="https://x.ac.uk/old-fees-page", normalized_url="x.ac.uk/old-fees-page"
            ),
            # beyond the response cap of 2, but still in the SCANNED set ->
            # present on the site, must not be flagged stale
            WhitelistEntry(
                id=9, url="https://x.ac.uk/about/history", normalized_url="x.ac.uk/about/history"
            ),
        ],
    )

    result = asyncio.run(
        discover_links(None, Settings(), "uni-x", "https://x.ac.uk", limit=2)  # type: ignore[arg-type]
    )

    assert [stale.id for stale in result.stale_whitelisted] == [7]
    assert result.stale_whitelisted[0].url == "https://x.ac.uk/old-fees-page"


def test_keyword_filtered_scan_never_flags_stale_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_fetch(
        settings: Settings, site_url: str, limit: int, search: str | None = None
    ) -> list[str]:
        return ["https://x.ac.uk/fees", "https://x.ac.uk/costs"]

    async def fake_whitelisted(engine: object, university_id: str) -> set[str]:
        return {"x.ac.uk/accommodation"}

    async def entries_must_not_be_called(engine: object, university_id: str) -> list[Any]:
        raise AssertionError("a keyword-filtered scan proves nothing about absence")

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.link_discovery.fetch_site_links", fake_fetch)
    monkeypatch.setattr("app.services.whitelist.get_normalized_whitelist", fake_whitelisted)
    monkeypatch.setattr(
        "app.services.whitelist.get_active_whitelist_entries", entries_must_not_be_called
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

    assert result.stale_whitelisted == []
