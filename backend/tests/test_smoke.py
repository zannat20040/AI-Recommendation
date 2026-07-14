"""Smoke test against real services. Excluded from the default run; use `pytest -m smoke`.

Requires: docker compose up -d (Postgres/Redis/Mongo) and PINECONE_API_KEY in backend/.env.
"""

import pytest
from fastapi.testclient import TestClient

from app.main import app

pytestmark = pytest.mark.smoke

SERVICES = ("postgres", "redis", "pinecone", "mongodb")


def test_all_four_services_connect() -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    for name in SERVICES:
        assert body["services"][name]["connected"] is True, f"{name}: {body['services'][name]}"
