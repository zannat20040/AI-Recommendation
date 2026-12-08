"""The approved-recommendation and university Pinecone queries start together once
zero alumni candidates are confirmed (matching._start_tier_prefetch), and a result is
only reused when the real call asks with the exact same inputs."""

import asyncio
import threading
from typing import Any

import pytest

from app.services import matching
from app.services.matching import _TierPrefetch
from tests.test_matching_approved_corpus import (
    _async_return,
    _FakeMatch,
    _FakeSettings,
    _patch_common,
    _student,
)


def _record_calls(calls: list[tuple[str, tuple[str, ...]]], kind: str, result: list[Any]):
    def _query(settings: object, embedding: object, ids: list[str]) -> list[Any]:
        calls.append((kind, tuple(ids)))
        return result

    return _query


def test_prefetch_returns_the_started_result_for_identical_inputs() -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []
    query = _record_calls(calls, "approved", ["hit"])

    async def scenario() -> Any:
        prefetch = _TierPrefetch()
        prefetch.start("approved", query, _FakeSettings(), [0.0], ["a", "b"])  # type: ignore[arg-type]
        return await prefetch.run("approved", query, _FakeSettings(), [0.0], ["a", "b"])  # type: ignore[arg-type]

    assert asyncio.run(scenario()) == ["hit"]
    assert calls == [("approved", ("a", "b"))]  # ran once, not twice


def test_prefetch_runs_a_fresh_query_when_the_inputs_differ() -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []
    query = _record_calls(calls, "universities", ["hit"])

    async def scenario() -> Any:
        prefetch = _TierPrefetch()
        prefetch.start("universities", query, _FakeSettings(), [0.0], ["a", "b"])  # type: ignore[arg-type]
        # same kind but a smaller pool (an exclusion was applied) -- must not reuse
        result = await prefetch.run("universities", query, _FakeSettings(), [0.0], ["a"])  # type: ignore[arg-type]
        await asyncio.sleep(0.3)  # let the unused started query finish and record itself
        return result

    assert asyncio.run(scenario()) == ["hit"]
    assert sorted(calls) == [("universities", ("a",)), ("universities", ("a", "b"))]


def test_pure_fallback_path_starts_both_queries_together_and_runs_each_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_common(monkeypatch, alumni_candidates={})
    calls: list[tuple[str, tuple[str, ...]]] = []
    in_flight = threading.Barrier(2, timeout=5)

    def _approved(settings: object, emb: object, ids: list[str]) -> list[Any]:
        calls.append(("approved", tuple(ids)))
        in_flight.wait()  # only returns if the university query is running at the same time
        return []

    def _universities(settings: object, emb: object, ids: list[str]) -> list[Any]:
        calls.append(("universities", tuple(ids)))
        in_flight.wait()
        return [_FakeMatch(str(i), 0.83, {"master_university_id": f"uni-{i}"}) for i in range(5)]

    monkeypatch.setattr(
        matching,
        "_hard_filter_approved_recommendations",
        lambda engine, student: _async_return(
            {"apr-1": ("uni-x", "Uni X", None, None, None, None, None, None)}
        ),
    )
    monkeypatch.setattr(
        matching,
        "_hard_filter_universities",
        lambda engine, student: _async_return(
            {f"uni-{i}": (f"Uni {i}", None, None) for i in range(5)}
        ),
    )
    monkeypatch.setattr(matching, "_query_approved_recommendations_sync", _approved)
    monkeypatch.setattr(matching, "_query_universities_raw_sync", _universities)
    monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))

    path, candidates, _ids = asyncio.run(
        matching._compute_path_and_candidates(object(), _FakeSettings(), _student())  # type: ignore[arg-type]
    )

    assert path == "university_fallback"
    assert len(candidates) == 5
    assert sorted(kind for kind, _ in calls) == ["approved", "universities"]  # once each
