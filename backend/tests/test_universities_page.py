"""Server-side paging for the Universities list: the pure filter/sort/page
rules (page_universities) and the GET /universities/page route."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.overview import (
    ChunkCounts,
    UniversityListPage,
    UniversitySummary,
    page_universities,
)


def _uni(
    uid: str,
    name: str,
    country: str | None = "United Kingdom",
    *,
    scraped: int = 1,
    staging: int = 0,
    flagged: int = 0,
    orphaned: int = 0,
    retryable: int = 0,
    needs_paste: int = 0,
) -> UniversitySummary:
    return UniversitySummary(
        master_university_id=uid,
        university_name=name,
        country=country,
        last_updated="2026-01-01T00:00:00",  # type: ignore[arg-type]
        chunks=ChunkCounts(
            scraped=scraped,
            staging=staging,
            flagged=flagged,
            orphaned=orphaned,
            retryable_orphaned=retryable,
        ),
        pages_needing_paste=needs_paste,
    )


def _kw(**over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "page": 1,
        "page_size": 10,
        "search": None,
        "country": None,
        "only_needs_sync_retry": False,
        "sort": "name",
    }
    args.update(over)
    return args


def _ids(page: UniversityListPage) -> list[str]:
    return [u.master_university_id for u in page.items]


DATA = [
    _uni("uni-c", "Coventry University", "united kingdom", scraped=5, flagged=2, needs_paste=3),
    _uni("uni-a", "aarhus University", "Denmark", scraped=0, staging=0, retryable=1, orphaned=1),
    _uni("uni-b", "Brunel University", None, scraped=9, staging=2, orphaned=4, needs_paste=1),
    _uni("uni-d", "Dundee College", "Denmark", scraped=0, staging=3, flagged=7),
]


def test_default_is_name_order_ignoring_case() -> None:
    page = page_universities(DATA, **_kw())
    assert _ids(page) == ["uni-a", "uni-b", "uni-c", "uni-d"]
    assert (page.total, page.total_pages, page.total_universities) == (4, 1, 4)


def test_pages_split_without_repeats_and_clamp_past_the_end() -> None:
    p1 = page_universities(DATA, **_kw(page_size=3))
    p2 = page_universities(DATA, **_kw(page=2, page_size=3))
    assert _ids(p1) == ["uni-a", "uni-b", "uni-c"] and _ids(p2) == ["uni-d"]
    assert p1.total_pages == 2
    past = page_universities(DATA, **_kw(page=99, page_size=3))
    assert past.page == 2 and _ids(past) == ["uni-d"]
    empty = page_universities(DATA, **_kw(search="zzz"))
    assert (empty.total, empty.total_pages, empty.page, empty.items) == (0, 1, 1, [])


def test_search_matches_name_or_id_case_insensitively_and_trims() -> None:
    assert _ids(page_universities(DATA, **_kw(search="  COVENTRY "))) == ["uni-c"]
    assert _ids(page_universities(DATA, **_kw(search="UNI-B"))) == ["uni-b"]


def test_country_filter_is_case_insensitive_and_null_never_matches() -> None:
    page = page_universities(DATA, **_kw(country="DENMARK"))
    assert _ids(page) == ["uni-a", "uni-d"]
    assert _ids(page_universities(DATA, **_kw(country="united kingdom"))) == ["uni-c"]


def test_sync_retry_pill_filters_but_its_count_ignores_every_filter() -> None:
    page = page_universities(DATA, **_kw(only_needs_sync_retry=True))
    assert _ids(page) == ["uni-a"]
    narrowed = page_universities(DATA, **_kw(search="coventry"))
    assert narrowed.needs_sync_retry_count == 1 and narrowed.total_universities == 4


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("no_content", ["uni-a"]),  # nothing live AND nothing staged
        ("needs_paste", ["uni-c", "uni-b"]),  # filter, then most pages first
        ("staged", ["uni-d", "uni-b"]),  # filter, then most staged first
        ("missing_vectors", ["uni-b", "uni-a"]),  # filter, then most orphaned first
    ],
)
def test_filter_style_sorts_hide_non_matching_rows(sort: str, expected: list[str]) -> None:
    assert _ids(page_universities(DATA, **_kw(sort=sort))) == expected


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("country", ["uni-b", "uni-a", "uni-d", "uni-c"]),  # no country first, then A-Z
        ("live", ["uni-b", "uni-c", "uni-a", "uni-d"]),  # most live chunks first
        ("flagged", ["uni-d", "uni-c", "uni-a", "uni-b"]),  # most flagged first
    ],
)
def test_pure_sorts_reorder_everything_with_name_order_for_ties(
    sort: str, expected: list[str]
) -> None:
    assert _ids(page_universities(DATA, **_kw(sort=sort))) == expected


def test_countries_list_has_one_entry_per_case_insensitive_spelling() -> None:
    page = page_universities(DATA, **_kw())
    assert sorted(c.lower() for c in page.countries) == ["denmark", "united kingdom"]


def _fake_page() -> UniversityListPage:
    return page_universities(DATA, **_kw())


def test_route_passes_params_through_and_returns_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_list_universities_page(engine: object, **kwargs: Any) -> UniversityListPage:
        captured.update(kwargs)
        return _fake_page()

    monkeypatch.setattr("app.services.overview.list_universities_page", fake_list_universities_page)
    with TestClient(app) as client:
        response = client.get(
            "/universities/page",
            params={
                "page": 2,
                "search": "uni",
                "country": "denmark",
                "only_needs_sync_retry": "true",
                "sort": "live",
            },
        )
    assert response.status_code == 200
    assert captured == {
        "page": 2,
        "page_size": 20,
        "search": "uni",
        "country": "denmark",
        "only_needs_sync_retry": True,
        "sort": "live",
    }
    body = response.json()
    assert body["total_universities"] == 4 and len(body["items"]) == 4


def test_page_is_not_swallowed_by_the_university_id_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake(engine: object, **kwargs: Any) -> UniversityListPage:
        return _fake_page()

    monkeypatch.setattr("app.services.overview.list_universities_page", fake)
    with TestClient(app) as client:
        response = client.get("/universities/page")
    # reaching the paged handler (200 + a "total_pages" field) -- not the
    # /{university_id} detail route reading "page" as an id (that would 404)
    assert response.status_code == 200 and "total_pages" in response.json()


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"page_size": 0},
        {"page_size": 101},
        {"sort": "newest"},
        {"search": "x" * 101},
        {"country": "x" * 101},
    ],
)
def test_route_rejects_bad_params(params: dict[str, Any]) -> None:
    with TestClient(app) as client:
        response = client.get("/universities/page", params=params)
    assert response.status_code == 422


@pytest.mark.enforce_admin_auth
def test_route_requires_login() -> None:
    with TestClient(app) as client:
        response = client.get("/universities/page")
    assert response.status_code == 401
