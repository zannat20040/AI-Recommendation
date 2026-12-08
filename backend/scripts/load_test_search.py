"""Sends many fake students to POST /matching/search at once and reports the times.

  1. start the fake-service API (from backend/), with fake keys:
     GEMINI_API_KEY=fake GEMINI_API_KEYS_ADDITIONAL= PINECONE_API_KEY=fake \
     REDIS_URL=redis://localhost:6379/15 \
     python -m uvicorn load_test_app:app --app-dir scripts --port 8123 --workers 1
  2. python scripts/load_test_search.py --users 100

Only made-up students. This measures our own server, not Gemini's or Pinecone's limits.
"""

import argparse
import asyncio
import statistics
import time
from collections import Counter
from uuid import uuid4

import httpx


def student(number: int, run: str) -> dict[str, object]:
    return {
        "name": "Test Student",
        "email": "test@example.com",
        "phone": "+8801700000000",
        "previous_degree_level": "Bachelor's",
        "previous_major": f"Computer Science {run}-{number}",  # unique: no cache hit
        "cgpa": 3.4,
        "desired_degree_level": "Master's",
        "english_test": {"test_type": "ielts", "score": 6.5},
        "budget_annual_gbp": 40000,
        "priority": "high",
    }


async def main(url: str, users: int) -> None:
    run = uuid4().hex[:6]
    limits = httpx.Limits(max_connections=users, max_keepalive_connections=users)
    results: list[tuple[int, float, str]] = []

    async with httpx.AsyncClient(base_url=url, timeout=120, limits=limits) as client:

        async def one(number: int) -> None:
            start = time.perf_counter()
            try:
                response = await client.post("/matching/search", json=student(number, run))
                code, body = response.status_code, response.text
                kind = response.json().get("path", "") if code == 200 else body[:120]
            except httpx.HTTPError as exc:
                code, kind = 0, type(exc).__name__
            results.append((code, time.perf_counter() - start, kind))

        async def health() -> list[float]:
            times = []
            # its own connection, or it would wait behind the searches in the client
            async with httpx.AsyncClient(base_url=url, timeout=120) as probe_client:
                while len(results) < users:
                    start = time.perf_counter()
                    await probe_client.get("/load-stats")  # needs nothing: is the server stuck?
                    times.append(time.perf_counter() - start)
                    await asyncio.sleep(0.5)
            return times

        before = (await client.get("/load-stats")).json()["pinecone"]
        started = time.perf_counter()
        probe = asyncio.create_task(health())
        await asyncio.gather(*(one(n) for n in range(users)))
        total = time.perf_counter() - started
        health_times = await probe
        queries = (await client.get("/load-stats")).json()["pinecone"] - before

    ok = sorted(t for code, t, _ in results if code == 200)
    print(f"users={users} finished in {total:.1f}s")
    print(f"Pinecone queries per search: {queries / users:.1f}")
    print("status:", dict(Counter(code for code, _, _ in results)))
    print("answers:", dict(Counter(kind for _, _, kind in results)))
    if ok:
        p95 = ok[max(0, int(len(ok) * 0.95) - 1)]
        print(
            f"search time: median {statistics.median(ok):.1f}s, p95 {p95:.1f}s, max {ok[-1]:.1f}s"
        )
    if health_times:
        print(f"a trivial request while loaded: max {max(health_times):.2f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8123")
    parser.add_argument("--users", type=int, default=50)
    args = parser.parse_args()
    asyncio.run(main(args.url, args.users))
