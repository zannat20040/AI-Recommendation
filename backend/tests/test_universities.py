from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.link_discovery import (
    DiscoveredLink,
    LinkDiscoveryError,
    LinkDiscoveryNotConfiguredError,
    SiteUnreachableOrEmptyError,
)
from app.services.universities import (
    UniversityAlreadyExistsError,
    UniversityCreate,
    UniversityNotFoundError,
    UniversityRead,
)
from app.services.whitelist import (
    WhitelistEntry,
    WhitelistRemovedEntry,
    WhitelistResult,
    WhitelistUrlNotFoundError,
)


def _read(payload: UniversityCreate, university_id: str) -> UniversityRead:
    return UniversityRead(
        **payload.model_dump()
        | {"master_university_id": university_id, "last_updated": datetime(2026, 7, 14)}
    )


def test_create_university_returns_201(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_create(engine: object, payload: UniversityCreate) -> UniversityRead:
        return _read(payload, payload.master_university_id or "uni-generated")

    monkeypatch.setattr("app.services.universities.create_university", fake_create)

    with TestClient(app) as client:
        response = client.post(
            "/universities",
            json={"master_university_id": "uni-oxford", "university_name": "University of Oxford"},
        )

    assert response.status_code == 201
    body = response.json()
    assert body["master_university_id"] == "uni-oxford"
    assert body["university_name"] == "University of Oxford"
    assert body["min_ielts_required"] == 99.0  # schema default


def test_create_university_duplicate_returns_409(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_create(engine: object, payload: UniversityCreate) -> UniversityRead:
        raise UniversityAlreadyExistsError("uni-oxford")

    monkeypatch.setattr("app.services.universities.create_university", fake_create)

    with TestClient(app) as client:
        response = client.post(
            "/universities",
            json={"master_university_id": "uni-oxford", "university_name": "University of Oxford"},
        )

    assert response.status_code == 409


def test_create_university_requires_name() -> None:
    with TestClient(app) as client:
        response = client.post("/universities", json={"master_university_id": "uni-x"})

    assert response.status_code == 422


def test_whitelist_returns_added_and_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_add(engine: object, university_id: str, urls: list[str]) -> WhitelistResult:
        return WhitelistResult(
            added=[WhitelistEntry(id=1, url=urls[0], normalized_url="x.com/fees")],
            skipped_existing=urls[1:],
        )

    monkeypatch.setattr("app.services.whitelist.add_urls", fake_add)

    with TestClient(app) as client:
        response = client.post(
            "/universities/uni-x/whitelist",
            json={"urls": ["http://x.com/fees/", "https://x.com/fees?ref=nav"]},
        )

    assert response.status_code == 201
    body = response.json()
    assert body["added"] == [{"id": 1, "url": "http://x.com/fees/", "normalized_url": "x.com/fees"}]
    assert body["skipped_existing"] == ["https://x.com/fees?ref=nav"]


def test_whitelist_unknown_university_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_add(engine: object, university_id: str, urls: list[str]) -> WhitelistResult:
        raise UniversityNotFoundError(university_id)

    monkeypatch.setattr("app.services.whitelist.add_urls", fake_add)

    with TestClient(app) as client:
        response = client.post(
            "/universities/uni-missing/whitelist", json={"urls": ["https://x.com/fees"]}
        )

    assert response.status_code == 404


def test_whitelist_rejects_empty_url_list() -> None:
    with TestClient(app) as client:
        response = client.post("/universities/uni-x/whitelist", json={"urls": []})

    assert response.status_code == 422


def test_remove_whitelist_url_flags_not_deletes(monkeypatch: pytest.MonkeyPatch) -> None:
    flagged: dict[str, object] = {}

    async def fake_flag(engine: object, university_id: str, url_id: int) -> WhitelistRemovedEntry:
        flagged["university_id"] = university_id
        flagged["url_id"] = url_id
        return WhitelistRemovedEntry(id=url_id, url="https://x.com/dead", status="removed")

    monkeypatch.setattr("app.services.whitelist.flag_url_removed", fake_flag)

    with TestClient(app) as client:
        response = client.post("/universities/uni-x/whitelist/15/remove")

    assert response.status_code == 200
    assert response.json() == {"id": 15, "url": "https://x.com/dead", "status": "removed"}
    assert flagged == {"university_id": "uni-x", "url_id": 15}


def test_remove_whitelist_url_unknown_id_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_flag(engine: object, university_id: str, url_id: int) -> WhitelistRemovedEntry:
        raise WhitelistUrlNotFoundError(url_id)

    monkeypatch.setattr("app.services.whitelist.flag_url_removed", fake_flag)

    with TestClient(app) as client:
        response = client.post("/universities/uni-x/whitelist/999/remove")

    assert response.status_code == 404


def test_scrape_enqueues_task_and_returns_202(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    delayed: dict[str, str] = {}

    def fake_delay(university_id: str) -> SimpleNamespace:
        delayed["university_id"] = university_id
        return SimpleNamespace(id="celery-task-123")

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.api.routes.universities.scrape_university.delay", fake_delay)

    with TestClient(app) as client:
        response = client.post("/universities/uni-x/scrape")

    assert response.status_code == 202
    assert response.json() == {"task_id": "celery-task-123", "master_university_id": "uni-x"}
    assert delayed["university_id"] == "uni-x"


def test_scrape_unknown_university_returns_404_without_enqueuing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return False

    def fake_delay(university_id: str) -> SimpleNamespace:
        raise AssertionError("must not enqueue for an unknown university")

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.api.routes.universities.scrape_university.delay", fake_delay)

    with TestClient(app) as client:
        response = client.post("/universities/uni-missing/scrape")

    assert response.status_code == 404


def test_discover_links_returns_tagged_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_discover(*args: object, **kwargs: object) -> list[DiscoveredLink]:
        return [
            DiscoveredLink(
                url="https://x.ac.uk/tuition-fees",
                normalized_url="x.ac.uk/tuition-fees",
                suggested_data_type="tuition_fees",
                already_whitelisted=False,
            ),
            DiscoveredLink(
                url="https://x.ac.uk/accommodation",
                normalized_url="x.ac.uk/accommodation",
                suggested_data_type="accommodation",
                already_whitelisted=True,
            ),
        ]

    monkeypatch.setattr("app.services.link_discovery.discover_links", fake_discover)

    with TestClient(app) as client:
        response = client.post(
            "/universities/uni-x/discover-links", json={"url": "https://x.ac.uk"}
        )

    assert response.status_code == 200
    links = response.json()["links"]
    assert len(links) == 2
    assert links[0]["suggested_data_type"] == "tuition_fees"
    assert links[1]["already_whitelisted"] is True


def test_discover_links_rejects_more_than_five_keywords() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/universities/uni-x/discover-links",
            json={
                "url": "https://x.ac.uk",
                "search": "fees, apply, housing, visa, intake, ranking",
            },
        )

    assert response.status_code == 422
    assert "at most 5 comma-separated keywords, got 6" in response.text


def test_discover_links_unconfigured_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_discover(*args: object, **kwargs: object) -> list[DiscoveredLink]:
        raise LinkDiscoveryNotConfiguredError()

    monkeypatch.setattr("app.services.link_discovery.discover_links", fake_discover)

    with TestClient(app) as client:
        response = client.post(
            "/universities/uni-x/discover-links", json={"url": "https://x.ac.uk"}
        )

    assert response.status_code == 503
    assert "FIRECRAWL_API_KEY" in response.json()["detail"]


def test_discover_links_seed_only_site_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_discover(*args: object, **kwargs: object) -> list[DiscoveredLink]:
        raise SiteUnreachableOrEmptyError("https://not-a-real-site-xyz123.com")

    monkeypatch.setattr("app.services.link_discovery.discover_links", fake_discover)

    with TestClient(app) as client:
        response = client.post(
            "/universities/uni-x/discover-links",
            json={"url": "https://not-a-real-site-xyz123.com"},
        )

    assert response.status_code == 422
    assert "unreachable, empty, or the URL is misspelled" in response.json()["detail"]


def test_discover_links_upstream_failure_returns_502(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_discover(*args: object, **kwargs: object) -> list[DiscoveredLink]:
        raise LinkDiscoveryError("Firecrawl map request failed: boom")

    monkeypatch.setattr("app.services.link_discovery.discover_links", fake_discover)

    with TestClient(app) as client:
        response = client.post(
            "/universities/uni-x/discover-links", json={"url": "https://x.ac.uk"}
        )

    assert response.status_code == 502
