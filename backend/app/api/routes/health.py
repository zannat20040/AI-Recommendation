import asyncio
from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from app.services import health as health_service
from app.services.health import ServiceStatus

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    services: dict[str, ServiceStatus]


@router.get("/health", response_model=HealthResponse)
async def health(request: Request, response: Response) -> HealthResponse:
    clients = request.app.state.clients
    settings = request.app.state.settings
    postgres, redis, pinecone, mongodb = await asyncio.gather(
        health_service.run_check(health_service.check_postgres(clients.engine)),
        health_service.run_check(health_service.check_redis(clients.redis)),
        health_service.run_check(
            health_service.check_pinecone(
                clients.pinecone,
                [settings.pinecone_university_index, settings.pinecone_alumni_index],
            )
        ),
        health_service.run_check(health_service.check_mongo(clients.mongo)),
    )
    services = {"postgres": postgres, "redis": redis, "pinecone": pinecone, "mongodb": mongodb}
    overall: Literal["ok", "degraded"] = (
        "ok" if all(s.connected for s in services.values()) else "degraded"
    )
    if overall == "degraded":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(status=overall, services=services)
