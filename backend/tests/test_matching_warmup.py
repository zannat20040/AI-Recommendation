import asyncio

from app.core.config import Settings
from app.services import matching_retrieval as retrieval


def _settings(api_key: str = "fake-key") -> Settings:
    return Settings(pinecone_api_key=api_key)


def test_warm_matching_builds_each_index_handle_and_topic_embeddings(monkeypatch) -> None:
    built: list[str] = []
    warmed: list[bool] = []

    def fake_get_index(api_key: str, index_name: str):
        built.append(index_name)

    async def fake_warm_topics(settings: Settings) -> None:
        warmed.append(True)

    llm_built: list[bool] = []
    embedder_built: list[bool] = []
    monkeypatch.setattr(retrieval, "_get_index", fake_get_index)
    monkeypatch.setattr(retrieval, "warm_topic_embeddings", fake_warm_topics)
    monkeypatch.setattr(retrieval, "get_shared_structured_llm", lambda s: llm_built.append(True))
    monkeypatch.setattr(retrieval, "get_shared_embedder", lambda s: embedder_built.append(True))
    settings = _settings()

    asyncio.run(retrieval.warm_matching(settings))

    assert sorted(built) == sorted(
        [
            settings.pinecone_alumni_index,
            settings.pinecone_approved_corpus_index,
            settings.pinecone_university_index,
        ]
    )
    assert warmed == [True]
    assert llm_built == [True]
    assert embedder_built == [True]  # built in a worker thread, never on the event loop


def test_warm_matching_never_raises_when_a_step_fails(monkeypatch) -> None:
    def failing_get_index(api_key: str, index_name: str):
        raise RuntimeError("pinecone down")

    async def fake_warm_topics(settings: Settings) -> None:
        return None

    def failing_llm(settings: Settings):
        raise RuntimeError("llm not configured")

    monkeypatch.setattr(retrieval, "_get_index", failing_get_index)
    monkeypatch.setattr(retrieval, "warm_topic_embeddings", fake_warm_topics)
    monkeypatch.setattr(retrieval, "get_shared_structured_llm", failing_llm)
    monkeypatch.setattr(retrieval, "get_shared_embedder", failing_llm)

    asyncio.run(retrieval.warm_matching(_settings()))


def test_warm_matching_does_nothing_without_a_pinecone_key(monkeypatch) -> None:
    def unexpected(*args, **kwargs):
        raise AssertionError("must not be called without a key")

    monkeypatch.setattr(retrieval, "_get_index", unexpected)
    monkeypatch.setattr(retrieval, "warm_topic_embeddings", unexpected)
    monkeypatch.setattr(retrieval, "get_shared_structured_llm", unexpected)
    monkeypatch.setattr(retrieval, "get_shared_embedder", unexpected)

    asyncio.run(retrieval.warm_matching(_settings(api_key="")))
