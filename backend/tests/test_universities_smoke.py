"""Smoke test for the universities/whitelist SQL against real Postgres.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings, get_settings
from app.main import app

pytestmark = pytest.mark.smoke


async def _cleanup_university(university_id: str) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


def test_create_university_and_whitelist_roundtrip() -> None:
    university_id = f"uni-smoke-{uuid4().hex[:8]}"

    try:
        with TestClient(app) as client:
            created = client.post(
                "/universities",
                json={
                    "master_university_id": university_id,
                    "university_name": "Smoke Test University",
                    "min_ielts_required": 6.5,
                    "available_intakes": ["september", "january"],
                    "available_degrees": [],
                },
            )
            assert created.status_code == 201, created.text
            assert created.json()["available_intakes"] == ["september", "january"]

            duplicate = client.post(
                "/universities",
                json={"master_university_id": university_id, "university_name": "Dup"},
            )
            assert duplicate.status_code == 409, duplicate.text

            # protocol/query/trailing-slash variants of one page → one whitelist row
            added = client.post(
                f"/universities/{university_id}/whitelist",
                json={"urls": ["http://x.com/fees/", "https://x.com/fees?ref=nav"]},
            )
            assert added.status_code == 201, added.text
            body = added.json()
            assert len(body["added"]) == 1
            assert body["added"][0]["normalized_url"] == "x.com/fees"
            assert body["skipped_existing"] == ["https://x.com/fees?ref=nav"]

            # re-submitting is a no-op: the row already exists in Postgres
            resubmitted = client.post(
                f"/universities/{university_id}/whitelist",
                json={"urls": ["HTTPS://X.com/fees"]},
            )
            assert resubmitted.status_code == 201, resubmitted.text
            assert resubmitted.json()["added"] == []
            assert resubmitted.json()["skipped_existing"] == ["HTTPS://X.com/fees"]

            missing = client.post(
                "/universities/uni-does-not-exist/whitelist",
                json={"urls": ["https://x.com/fees"]},
            )
            assert missing.status_code == 404, missing.text
    finally:
        asyncio.run(_cleanup_university(university_id))


@pytest.mark.skipif(not Settings().firecrawl_api_key, reason="FIRECRAWL_API_KEY is not configured")
def test_discover_links_real_domain_returns_non_empty_link_tree() -> None:
    """Maps a real domain through the live Firecrawl API."""
    university_id = f"uni-smoke-{uuid4().hex[:8]}"

    try:
        with TestClient(app) as client:
            created = client.post(
                "/universities",
                json={
                    "master_university_id": university_id,
                    "university_name": "Smoke Test University",
                },
            )
            assert created.status_code == 201, created.text

            response = client.post(
                f"/universities/{university_id}/discover-links",
                json={"url": "https://www.ox.ac.uk", "limit": 25},
            )

        assert response.status_code == 200, response.text
        links = response.json()["links"]
        assert len(links) > 0
        for link in links:
            assert link["url"]
            assert link["normalized_url"]
    finally:
        asyncio.run(_cleanup_university(university_id))
