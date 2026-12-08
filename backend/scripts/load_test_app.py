"""The real API with Gemini and Pinecone replaced by slow fakes, for load tests only.

Postgres and Redis are real, so use a development database. Run it with fake keys
so that a missed call fails instead of spending quota (see load_test_search.py).
"""

import asyncio
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any, get_origin

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.routes.matching import matching_search_rate_limit
from app.core.config import get_settings
from app.main import app
from app.services import matching_ranking, matching_retrieval

# measured on real searches (docs/MEASURE.md): one Pinecone query ~0.4s
PINECONE_SECONDS = float(os.getenv("LOAD_PINECONE_SECONDS", "0.4"))
EMBED_SECONDS = float(os.getenv("LOAD_EMBED_SECONDS", "1.0"))
LLM_SECONDS = float(os.getenv("LOAD_LLM_SECONDS", "6.0"))


def _chunks_by_university() -> dict[str, list[int]]:
    # in its own thread: with --workers this module is imported inside a running loop
    with ThreadPoolExecutor(max_workers=1) as pool:
        rows = pool.submit(lambda: asyncio.run(_chunks_async())).result()
    out: dict[str, list[int]] = {}
    for university, chunk in rows:
        out.setdefault(university, []).append(chunk)
    return out


async def _chunks_async() -> list[Any]:
    engine = create_async_engine(get_settings().database_url)
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT master_university_id, chunk_id FROM university_chunks "
                    "WHERE status = 'scraped' ORDER BY chunk_id"
                )
            )
        ).all()
    await engine.dispose()
    return list(rows)


CHUNKS = _chunks_by_university()


QUERIES = {"pinecone": 0}


class FakeIndex:
    def query(self, *, filter: dict[str, Any], top_k: int, **_: Any) -> Any:
        QUERIES["pinecone"] += 1
        time.sleep(PINECONE_SECONDS)  # blocking, like the real client
        key, rule = next(iter(filter.items()))
        wanted = rule.get("$in") or [rule.get("$eq")]
        matches = []
        for value in wanted:
            if key == "master_university_id":
                matches += [
                    SimpleNamespace(id=str(c), score=0.8, metadata={"master_university_id": value})
                    for c in CHUNKS.get(value, [])[:5]
                ]
        return SimpleNamespace(matches=matches[:top_k])


class FakeEmbedder:
    async def embed_batch(self, texts: list[str], *, task_type: str) -> list[list[float]]:
        await asyncio.sleep(EMBED_SECONDS)
        return [[0.0] * 1024 for _ in texts]


class FakeLLM:
    model = "load-test"

    async def generate_structured(self, *, system: str, user: str, schema: Any) -> Any:
        await asyncio.sleep(LLM_SECONDS)
        values: dict[str, Any] = {}
        for name, field in schema.model_fields.items():
            values[name] = [] if get_origin(field.annotation) is list else "load test"
        return schema.model_construct(**values)


matching_retrieval._get_index = lambda api_key, index_name: FakeIndex()
for module in list(sys.modules.values()):
    if getattr(module, "__name__", "").startswith("app."):
        if hasattr(module, "get_shared_embedder"):
            module.get_shared_embedder = lambda settings: FakeEmbedder()
        if hasattr(module, "get_shared_structured_llm"):
            module.get_shared_structured_llm = lambda settings: FakeLLM()
assert matching_ranking  # imported above so its names are patched too
app.dependency_overrides[matching_search_rate_limit] = lambda: None


@app.get("/load-stats")
async def load_stats() -> dict[str, int]:
    return QUERIES
