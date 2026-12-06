from app.core.config import Settings
from app.services import gemini_embed


def _count_builds(monkeypatch) -> list[Settings]:
    built: list[Settings] = []

    def fake_get_embedder(settings: Settings):
        built.append(settings)
        return object()

    monkeypatch.setattr(gemini_embed, "get_embedder", fake_get_embedder)
    monkeypatch.setattr(gemini_embed, "_shared_embedder_cache", {})
    return built


def test_shared_embedder_is_built_once_for_the_same_settings(monkeypatch) -> None:
    built = _count_builds(monkeypatch)
    settings = Settings(gemini_api_key="key-one")

    first = gemini_embed.get_shared_embedder(settings)
    second = gemini_embed.get_shared_embedder(settings)

    assert first is second
    assert len(built) == 1


def test_shared_embedder_is_rebuilt_when_the_key_list_changes(monkeypatch) -> None:
    built = _count_builds(monkeypatch)

    first = gemini_embed.get_shared_embedder(Settings(gemini_api_key="key-one"))
    second = gemini_embed.get_shared_embedder(Settings(gemini_api_key="key-two"))

    assert first is not second
    assert len(built) == 2


def test_get_embedder_itself_still_builds_a_new_embedder_each_call(monkeypatch) -> None:
    settings = Settings(gemini_api_key="key-one")

    assert gemini_embed.get_embedder(settings) is not gemini_embed.get_embedder(settings)


def test_two_callers_at_once_trigger_a_single_build(monkeypatch) -> None:
    import threading
    import time

    builds: list[int] = []

    def slow_get_embedder(settings: Settings):
        builds.append(1)
        time.sleep(0.2)
        return object()

    monkeypatch.setattr(gemini_embed, "get_embedder", slow_get_embedder)
    monkeypatch.setattr(gemini_embed, "_shared_embedder_cache", {})
    settings = Settings(gemini_api_key="key-one")
    results: list[object] = []

    def call() -> None:
        results.append(gemini_embed.get_shared_embedder(settings))

    threads = [threading.Thread(target=call) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(builds) == 1
    assert len({id(r) for r in results}) == 1
