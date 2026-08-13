from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from pinecone import Pinecone
from pymongo import AsyncMongoClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings


@dataclass
class Clients:
    engine: AsyncEngine
    redis: Redis
    pinecone: Pinecone | None
    mongo: AsyncMongoClient


@asynccontextmanager
async def lifespan_clients(settings: Settings) -> AsyncIterator[Clients]:
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    # Explicit timeouts -- redis-py's default is None (no bound at all), so a
    # dropped/dead connection previously hung on the OS's own TCP timeout
    # (real-observed: ~8s) before finally raising. 3s fails fast enough for
    # a login request to feel broken-but-quick rather than hung.
    redis: Redis = Redis.from_url(settings.redis_url, socket_connect_timeout=3, socket_timeout=3)
    pinecone = Pinecone(api_key=settings.pinecone_api_key) if settings.pinecone_api_key else None
    mongo: AsyncMongoClient = AsyncMongoClient(settings.mongo_url)
    try:
        yield Clients(engine=engine, redis=redis, pinecone=pinecone, mongo=mongo)
    finally:
        await mongo.close()
        await redis.aclose()
        await engine.dispose()
