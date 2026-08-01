"""Integration test for POST /universities/{id}/discover-links.

The Firecrawl boundary is served from a recorded /v1/map response through
httpx.MockTransport, so everything on our side of the wire runs for real:
route wiring, the httpx request (URL, auth header, JSON body), response
parsing, URL normalization, dedup, and data_type tagging. Only the two
external boundaries are faked — Firecrawl (recorded payload) and Postgres
(university exists, one URL already whitelisted).

For the same flow against the live Firecrawl API and real Postgres, see
tests/test_universities_smoke.py (runs with -m smoke when
FIRECRAWL_API_KEY is configured).
"""

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app
from tests.conftest import ADMIN_AUTH_HEADERS

# Recorded from a real Firecrawl POST /v1/map response shape for a
# www.ox.ac.uk crawl (link list trimmed). Includes a trailing-slash
# duplicate of the fees page to prove dedup happens on the live path.
RECORDED_MAP_RESPONSE: dict[str, Any] = {
    "success": True,
    "links": [
        "https://www.ox.ac.uk",
        "https://www.ox.ac.uk/admissions",
        "https://www.ox.ac.uk/admissions/undergraduate/fees-and-funding",
        "https://www.ox.ac.uk/admissions/undergraduate/fees-and-funding/",
        "https://www.ox.ac.uk/students/accommodation",
        "https://www.ox.ac.uk/about/organisation",
        "https://www.ox.ac.uk/news-and-events",
        "https://www.ox.ac.uk/admissions/graduate/applying-to-oxford",
    ],
}


# Recorded per-keyword /v1/map responses for search-guided maps. The
# admissions page appears in both (once with a trailing slash) to prove
# cross-keyword dedup.
RECORDED_SEARCH_RESPONSES: dict[str, list[str]] = {
    "fees": [
        "https://www.ox.ac.uk/admissions/undergraduate/fees-and-funding",
        "https://www.ox.ac.uk/admissions",
    ],
    "accommodation": [
        "https://www.ox.ac.uk/students/accommodation",
        "https://www.ox.ac.uk/admissions/",
    ],
}


@pytest.fixture()
def firecrawl_recorder(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Serve recorded Firecrawl responses and capture every outgoing request."""
    captured: dict[str, Any] = {"requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured["requests"].append(
            {
                "url": str(request.url),
                "authorization": request.headers.get("authorization"),
                "body": body,
            }
        )
        search = body.get("search")
        if search is not None:
            return httpx.Response(
                200, json={"success": True, "links": RECORDED_SEARCH_RESPONSES[search]}
            )
        return httpx.Response(200, json=RECORDED_MAP_RESPONSE)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def client_with_recorded_transport(**kwargs: Any) -> httpx.AsyncClient:
        return real_async_client(**kwargs | {"transport": transport})

    monkeypatch.setattr(httpx, "AsyncClient", client_with_recorded_transport)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "test-key")
    get_settings.cache_clear()
    yield captured
    get_settings.cache_clear()


@pytest.fixture()
def fake_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    async def university_exists(engine: object, university_id: str) -> bool:
        return True

    async def normalized_whitelist(engine: object, university_id: str) -> set[str]:
        return {"www.ox.ac.uk/students/accommodation"}

    monkeypatch.setattr("app.services.universities.university_exists", university_exists)
    monkeypatch.setattr("app.services.whitelist.get_normalized_whitelist", normalized_whitelist)


def test_discover_links_returns_non_empty_link_tree(
    firecrawl_recorder: dict[str, Any], fake_postgres: None
) -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-oxford/discover-links",
            json={"url": "https://www.ox.ac.uk", "limit": 100},
        )

    assert response.status_code == 200, response.text
    links = response.json()["links"]

    # the core assertion: a mapped domain yields a non-empty link tree
    assert len(links) > 0
    # 8 recorded links, one is a trailing-slash duplicate -> 7 unique
    assert len(links) == 7
    for link in links:
        assert set(link) == {"url", "normalized_url", "suggested_data_type", "already_whitelisted"}

    by_normalized = {link["normalized_url"]: link for link in links}
    fees = by_normalized["www.ox.ac.uk/admissions/undergraduate/fees-and-funding"]
    assert fees["suggested_data_type"] == "tuition_fees"
    assert by_normalized["www.ox.ac.uk/admissions"]["suggested_data_type"] == "admission_criteria"
    accommodation = by_normalized["www.ox.ac.uk/students/accommodation"]
    assert accommodation["suggested_data_type"] == "accommodation"
    assert accommodation["already_whitelisted"] is True
    assert by_normalized["www.ox.ac.uk/news-and-events"]["suggested_data_type"] is None
    assert sum(link["already_whitelisted"] for link in links) == 1

    # what actually went over the wire to Firecrawl — the fetch oversamples
    # (2x the requested limit) so dedup can't under-fill the response
    (request,) = firecrawl_recorder["requests"]
    assert request["url"] == "https://api.firecrawl.dev/v1/map"
    assert request["authorization"] == "Bearer test-key"
    assert request["body"] == {"url": "https://www.ox.ac.uk", "limit": 200}


def test_discover_links_multi_keyword_search_merges_and_dedupes(
    firecrawl_recorder: dict[str, Any], fake_postgres: None
) -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-oxford/discover-links",
            json={"url": "https://www.ox.ac.uk", "limit": 50, "search": "fees, accommodation"},
        )

    assert response.status_code == 200, response.text
    links = response.json()["links"]

    # one oversampled Firecrawl map request per keyword, each carrying its
    # search term
    assert [request["body"] for request in firecrawl_recorder["requests"]] == [
        {"url": "https://www.ox.ac.uk", "limit": 100, "search": "fees"},
        {"url": "https://www.ox.ac.uk", "limit": 100, "search": "accommodation"},
    ]

    # 4 recorded links across the two keywords; /admissions appears in both
    # (once with a trailing slash) and must come back exactly once. Order is
    # round-robin across keywords: fees[0], accommodation[0], fees[1] —
    # accommodation's second link is the duplicate, so it drops out
    assert [link["normalized_url"] for link in links] == [
        "www.ox.ac.uk/admissions/undergraduate/fees-and-funding",
        "www.ox.ac.uk/students/accommodation",
        "www.ox.ac.uk/admissions",
    ]
    by_normalized = {link["normalized_url"]: link for link in links}
    fees = by_normalized["www.ox.ac.uk/admissions/undergraduate/fees-and-funding"]
    assert fees["suggested_data_type"] == "tuition_fees"
    assert by_normalized["www.ox.ac.uk/students/accommodation"]["already_whitelisted"] is True


def test_discover_links_limit_caps_the_merged_deduped_list(
    firecrawl_recorder: dict[str, Any], fake_postgres: None
) -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-oxford/discover-links",
            json={"url": "https://www.ox.ac.uk", "limit": 2, "search": "fees, accommodation"},
        )

    assert response.status_code == 200, response.text
    links = response.json()["links"]

    # each keyword was fetched with an oversampled limit (2 * 2 = 4) ...
    assert [request["body"]["limit"] for request in firecrawl_recorder["requests"]] == [4, 4]
    # ... 3 unique links survive the merge, but the response is capped at 2 —
    # and round-robin interleaving means each keyword lands one link instead
    # of the first keyword taking both slots
    assert [link["normalized_url"] for link in links] == [
        "www.ox.ac.uk/admissions/undergraduate/fees-and-funding",
        "www.ox.ac.uk/students/accommodation",
    ]
