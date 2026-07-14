import asyncio

import pytest

from app.core.config import Settings
from app.services.link_discovery import discover_links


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
