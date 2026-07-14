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
    redis: Redis = Redis.from_url(settings.redis_url)
    pinecone = Pinecone(api_key=settings.pinecone_api_key) if settings.pinecone_api_key else None
    mongo: AsyncMongoClient = AsyncMongoClient(settings.mongo_url)
    try:
        yield Clients(engine=engine, redis=redis, pinecone=pinecone, mongo=mongo)
    finally:
        await mongo.close()
        await redis.aclose()
        await engine.dispose()
