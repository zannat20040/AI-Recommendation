import asyncio

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.health import ServiceStatus, check_pinecone

CHECKS = ("check_postgres", "check_redis", "check_pinecone", "check_mongo")


async def _connected(*args: object, **kwargs: object) -> ServiceStatus:
    return ServiceStatus(connected=True)


async def _down(*args: object, **kwargs: object) -> ServiceStatus:
    raise ConnectionError("connection refused")


def test_health_ok_when_all_services_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in CHECKS:
        monkeypatch.setattr(f"app.services.health.{name}", _connected)

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert set(body["services"]) == {"postgres", "redis", "pinecone", "mongodb"}
    assert all(service["connected"] for service in body["services"].values())


def test_health_degraded_when_a_service_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.health.check_postgres", _connected)
    monkeypatch.setattr("app.services.health.check_pinecone", _connected)
    monkeypatch.setattr("app.services.health.check_mongo", _connected)
    monkeypatch.setattr("app.services.health.check_redis", _down)

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["services"]["redis"]["connected"] is False
    assert "connection refused" in body["services"]["redis"]["detail"]
    assert body["services"]["postgres"]["connected"] is True


def test_pinecone_unconfigured_reports_detail() -> None:
    status = asyncio.run(check_pinecone(None, ["university", "alumni"]))

    assert status.connected is False
    assert status.detail is not None
    assert "PINECONE_API_KEY" in status.detail
