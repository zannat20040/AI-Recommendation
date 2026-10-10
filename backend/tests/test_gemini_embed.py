from app.core.config import Settings
from app.services.gemini_embed import (
    GeminiEmbedder,
    RetryingEmbedder,
    get_embedder_pool,
)


def test_get_embedder_pool_single_key_returns_one_adapter() -> None:
    settings = Settings(gemini_api_key="key-1", gemini_api_keys_additional="")
    pool = get_embedder_pool(settings)
    assert len(pool) == 1
    assert isinstance(pool[0], RetryingEmbedder)
    assert isinstance(pool[0].inner, GeminiEmbedder)


def test_get_embedder_pool_multi_key_returns_one_independent_adapter_per_key() -> None:
    """Real incident (2026-10): get_embedder's single RotatingEmbedder is
    STICKY (only moves off its current key on a real rate-limit error,
    which this project's own pacing is tuned to avoid triggering at all)
    -- a caller that wants to actually spread concurrent work across every
    real key needs its OWN separate adapter per key, not one shared
    rotating object. Each returned adapter must have its own rate
    limiter, confirmed here by checking they're distinct instances."""
    settings = Settings(gemini_api_key="key-1", gemini_api_keys_additional="key-2,key-3")
    pool = get_embedder_pool(settings)
    assert len(pool) == 3
    for adapter in pool:
        assert isinstance(adapter, RetryingEmbedder)
        assert isinstance(adapter.inner, GeminiEmbedder)
    inner_limiters = {id(a.inner._rate_limiter) for a in pool}
    assert len(inner_limiters) == 3  # every adapter has its own, independent limiter
