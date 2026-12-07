"""Text embedding via Gemini (gemini-embedding-001), replacing Pinecone's
hosted multilingual-e5-large inference everywhere this codebase embeds
text (2026-10: that hosted model hit its org-wide monthly token quota --
see roadmap §9.51). Deliberately mirrors llm.py's GeminiStructuredLLM /
RetryingStructuredLLM / RotatingStructuredLLM shape (same backoff ladder,
same per-key sliding-window pacing, same rotation-on-rate-limit logic) --
the two concerns are the same free-tier-Gemini-call problem, just a
different endpoint (embed_content vs generate_content) with a different
output shape, so the adapters are separate rather than forcing one
Protocol to cover both.

output_dimensionality is pinned to EMBED_DIMENSION (1024), real-confirmed
live to match the dimension every existing Pinecone index was already
created with -- every already-stored vector keeps its id/index, only the
embedding SOURCE changes. task_type is Gemini's equivalent of the e5
model's input_type "query"/"passage" split (matching_retrieval.py's own
docstring already explains that distinction): EMBED_TASK_QUERY for a
student's search text, EMBED_TASK_DOCUMENT for anything being indexed
(chunks, alumni stories, approved-corpus text).
"""

import asyncio
import re
import threading
from typing import Protocol

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from app.core.config import Settings
from app.services.llm import LLMNotConfiguredError, LLMOutputError, LLMRateLimitError
from app.services.llm_rate_limiter import (
    GEMINI_CALLS_PER_MINUTE,
    AsyncSlidingWindowRateLimiter,
    shared_gemini_limiter,
)

EMBED_DIMENSION = 1024
EMBED_TASK_QUERY = "RETRIEVAL_QUERY"
EMBED_TASK_DOCUMENT = "RETRIEVAL_DOCUMENT"

# Same conservative free-tier-RPM assumption as llm_rate_limiter.py's own
# GEMINI_CALLS_PER_MINUTE -- Google doesn't publish a separate documented
# ceiling for the embedding endpoint specifically, so this starts from the
# same number already proven safe for generate_content on these keys
# rather than guessing a higher one.
EMBED_CALL_TIMEOUT_SECONDS = 30.0
RATE_LIMIT_STATUS_CODES = {429, 503, 529}
RATE_LIMIT_BACKOFF_SECONDS = (8.0, 25.0, 60.0)
RATE_LIMIT_MAX_WAIT_SECONDS = 90.0

_RETRY_AFTER_PATTERN = re.compile(r"retry in ([\d.]+)\s*s", re.IGNORECASE)


def _parse_retry_after(message: str) -> float | None:
    match = _RETRY_AFTER_PATTERN.search(message)
    return float(match.group(1)) if match else None


class Embedder(Protocol):
    async def embed_batch(self, texts: list[str], *, task_type: str) -> list[list[float]]: ...


class GeminiEmbedder:
    def __init__(
        self,
        api_key: str,
        model: str,
        rate_limiter: AsyncSlidingWindowRateLimiter | None = None,
    ) -> None:
        self.model = model
        self._client = genai.Client(
            api_key=api_key,
            http_options=genai_types.HttpOptions(timeout=int(EMBED_CALL_TIMEOUT_SECONDS * 1000)),
        )
        self._rate_limiter = rate_limiter

    async def embed_batch(self, texts: list[str], *, task_type: str) -> list[list[float]]:
        if self._rate_limiter is not None:
            await self._rate_limiter.acquire()
        try:
            result = await self._client.aio.models.embed_content(
                model=self.model,
                contents=texts,
                config=genai_types.EmbedContentConfig(
                    output_dimensionality=EMBED_DIMENSION, task_type=task_type
                ),
            )
        except genai_errors.APIError as exc:
            if exc.code in RATE_LIMIT_STATUS_CODES:
                raise LLMRateLimitError(
                    f"gemini embed rate limited ({exc.code} {exc.status}): {exc.message}",
                    retry_after=_parse_retry_after(str(exc.message)),
                ) from exc
            raise
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            raise LLMRateLimitError(
                f"gemini embed call timed out or failed to connect: {exc}"
            ) from exc
        if not result.embeddings or len(result.embeddings) != len(texts):
            raise LLMOutputError("gemini returned no (or a mismatched number of) embeddings")
        return [e.values for e in result.embeddings]


class RetryingEmbedder:
    """Same backoff ladder as RetryingStructuredLLM (app/services/llm.py),
    scoped to embed_batch instead of generate_structured."""

    def __init__(self, inner: Embedder) -> None:
        self.inner = inner

    async def embed_batch(self, texts: list[str], *, task_type: str) -> list[list[float]]:
        attempt = 0
        while True:
            try:
                return await self.inner.embed_batch(texts, task_type=task_type)
            except LLMRateLimitError as exc:
                if attempt >= len(RATE_LIMIT_BACKOFF_SECONDS):
                    raise
                wait = min(
                    max(RATE_LIMIT_BACKOFF_SECONDS[attempt], exc.retry_after or 0.0),
                    RATE_LIMIT_MAX_WAIT_SECONDS,
                )
                await asyncio.sleep(wait)
                attempt += 1


class RotatingEmbedder:
    """Same sticky-rotation-on-rate-limit shape as RotatingStructuredLLM
    (app/services/llm.py) -- N real keys, each with its OWN independent
    AsyncSlidingWindowRateLimiter, so N keys give ~N x combined throughput,
    not just failover."""

    def __init__(self, adapters: list[GeminiEmbedder]) -> None:
        if not adapters:
            raise ValueError("RotatingEmbedder needs at least one adapter")
        self._adapters = adapters
        self._current = 0

    async def embed_batch(self, texts: list[str], *, task_type: str) -> list[list[float]]:
        last_exc: LLMRateLimitError | None = None
        for _ in range(len(self._adapters)):
            adapter = self._adapters[self._current]
            try:
                return await adapter.embed_batch(texts, task_type=task_type)
            except LLMRateLimitError as exc:
                last_exc = exc
                self._current = (self._current + 1) % len(self._adapters)
        assert last_exc is not None
        raise last_exc


def get_embedder(settings: Settings) -> Embedder:
    keys = settings.gemini_api_key_list
    if not keys:
        raise LLMNotConfiguredError("GEMINI_API_KEY")
    if len(keys) == 1:
        return RetryingEmbedder(GeminiEmbedder(keys[0], settings.gemini_embed_model))
    adapters = [
        GeminiEmbedder(
            key,
            settings.gemini_embed_model,
            rate_limiter=shared_gemini_limiter(settings, "embed", key)
            or AsyncSlidingWindowRateLimiter(GEMINI_CALLS_PER_MINUTE, 60.0),
        )
        for key in keys
    ]
    return RetryingEmbedder(RotatingEmbedder(adapters))


_shared_embedder_cache: dict[tuple[str, tuple[str, ...]], Embedder] = {}
_shared_embedder_lock = threading.Lock()


def get_shared_embedder(settings: Settings) -> Embedder:
    """Same as get_embedder, but built once per process. With many API keys,
    building it takes 14-17 s (one genai.Client per key), which every search paid
    before. Only for code that always runs on the API's single event loop: the
    client is tied to the loop it first ran on, so Celery tasks (a new loop per
    task) must keep using get_embedder. The first call blocks for seconds, so async
    code calls this through asyncio.to_thread, never directly on the event loop."""
    key = (settings.gemini_embed_model, tuple(settings.gemini_api_key_list))
    embedder = _shared_embedder_cache.get(key)
    if embedder is None:
        with _shared_embedder_lock:  # two callers at once wait for one build, not two
            embedder = _shared_embedder_cache.get(key)
            if embedder is None:
                embedder = get_embedder(settings)
                _shared_embedder_cache[key] = embedder
    return embedder
