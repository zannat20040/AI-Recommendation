import asyncio
from collections.abc import Coroutine
from typing import Any

from pinecone import Pinecone
from pydantic import BaseModel
from pymongo import AsyncMongoClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

CHECK_TIMEOUT_SECONDS = 5.0


class ServiceStatus(BaseModel):
    connected: bool
    detail: str | None = None


async def check_postgres(engine: AsyncEngine) -> ServiceStatus:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    return ServiceStatus(connected=True)


async def check_redis(redis: Redis) -> ServiceStatus:
    await redis.ping()
    return ServiceStatus(connected=True)


async def check_mongo(mongo: AsyncMongoClient) -> ServiceStatus:
    await mongo.admin.command("ping")
    return ServiceStatus(connected=True)


async def check_pinecone(pinecone: Pinecone | None, required_indexes: list[str]) -> ServiceStatus:
    if pinecone is None:
        return ServiceStatus(connected=False, detail="PINECONE_API_KEY is not configured")
    names = await asyncio.to_thread(lambda: pinecone.list_indexes().names())
    missing = [name for name in required_indexes if name not in names]
    if missing:
        return ServiceStatus(
            connected=False,
            detail=f"API reachable, but missing indexes: {', '.join(missing)}",
        )
    return ServiceStatus(connected=True)


async def run_check(check: Coroutine[Any, Any, ServiceStatus]) -> ServiceStatus:
    try:
        return await asyncio.wait_for(check, timeout=CHECK_TIMEOUT_SECONDS)
    except TimeoutError:
        return ServiceStatus(
            connected=False, detail=f"timed out after {CHECK_TIMEOUT_SECONDS:.0f}s"
        )
    except Exception as exc:  # a down service must degrade the report, not crash the endpoint
        return ServiceStatus(connected=False, detail=f"{type(exc).__name__}: {exc}")
