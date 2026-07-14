import asyncio

import pytest

from app.core.config import Settings
from app.services.link_discovery import discover_links, parse_search_keywords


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

    links = asyncio.run(
        discover_links(None, Settings(), "uni-x", "https://x.ac.uk", limit=100)  # type: ignore[arg-type]
    )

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

    links = asyncio.run(
        discover_links(None, Settings(), "uni-x", "https://x.ac.uk", limit=2)  # type: ignore[arg-type]
    )

    # fetched 2x the requested limit, but the deduped response is capped at 2
    assert fetch_limits == [4]
    assert [link.normalized_url for link in links] == [
        "x.ac.uk/tuition-fees",
        "x.ac.uk/accommodation",
    ]
