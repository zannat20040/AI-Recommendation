"""Cutover: completeness gating, flip ordering, bounded retry with revert, locks."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app
from app.services import cutover
from app.services.cutover import (
    CUTOVER_MAX_ATTEMPTS,
    CompletenessIssue,
    CutoverNotConfiguredError,
    CutoverReport,
    DeltaConsistencyError,
    FlipOutcome,
    PineconeFlipError,
    _flip_once,
    _FlipFailed,
    _set_pinecone_status_sync,
    run_cutover,
)

_SETTINGS = Settings(pinecone_api_key="pc-test")


# ── _flip_once: chunks + metadata in one transaction, Pinecone confirmed before commit ──


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows

    def mappings(self) -> "_FakeResult":
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeConn:
    def __init__(
        self,
        rows: list[Any],
        log: list[tuple[str, Any]],
        delta_row: dict[str, Any] | None,
        live: dict[str, Any] | None,
    ) -> None:
        self._rows = rows
        self._log = log
        self._delta_row = delta_row
        self._live = live

    async def execute(self, stmt: Any, params: dict[str, Any]) -> _FakeResult:
        if stmt is cutover._SELECT_FLIP_SETS_FOR_UPDATE:
            self._log.append(("select_for_update", params))
            return _FakeResult(self._rows)
        if stmt is cutover._SELECT_NEWEST_DELTA_FOR_UPDATE:
            self._log.append(("select_delta", params))
            return _FakeResult([self._delta_row] if self._delta_row else [])
        if stmt is cutover._SELECT_LIVE_METADATA_FOR_UPDATE:
            self._log.append(("select_live", params))
            return _FakeResult([self._live] if self._live else [])
        if stmt is cutover._FLIP_SCRAPED_TO_FLAGGED:
            self._log.append(("flip_to_flagged", params["chunk_ids"]))
        elif stmt is cutover._FLIP_STAGING_TO_SCRAPED:
            self._log.append(("flip_to_scraped", params["chunk_ids"]))
        elif stmt is cutover._STAMP_DELTA_APPLIED:
            self._log.append(("stamp_applied", params["delta_id"]))
        elif "UPDATE university_metadata SET" in str(stmt):
            self._log.append(("update_metadata", params))
        return _FakeResult([])


class _FakeEngine:
    def __init__(
        self,
        rows: list[Any],
        log: list[tuple[str, Any]],
        delta_row: dict[str, Any] | None = None,
        live: dict[str, Any] | None = None,
    ) -> None:
        self._rows = rows
        self._log = log
        self._delta_row = delta_row
        self._live = live

    @asynccontextmanager
    async def begin(self) -> Any:
        try:
            yield _FakeConn(self._rows, self._log, self._delta_row, self._live)
        except BaseException:
            self._log.append(("rollback", None))
            raise
        self._log.append(("commit", None))


_CHUNK_ROWS = [
    SimpleNamespace(chunk_id=1, status="scraped"),
    SimpleNamespace(chunk_id=2, status="scraped"),
    SimpleNamespace(chunk_id=3, status="staging"),
    SimpleNamespace(chunk_id=4, status="staging"),
    SimpleNamespace(chunk_id=5, status="staging"),
]


_DELTA_ROW = {
    "id": 42,
    "proposed_changes": {
        "average_tuition_fee_annual_gbp": {"current": 14000, "proposed": 15000},
        "min_ielts_required": {"current": 6.0, "proposed": 6.5},
    },
    "error": None,
    "applied_at": None,
}

_LIVE_ROW = {"average_tuition_fee_annual_gbp": 14000, "min_ielts_required": 6.0}


def _patch_pinecone_flip(monkeypatch: pytest.MonkeyPatch, log: list[tuple[str, Any]]) -> None:
    def fake_pinecone_flip(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
        log.append(("pinecone", statuses, confirm))

    monkeypatch.setattr("app.services.cutover._set_pinecone_status_sync", fake_pinecone_flip)


def test_flip_commits_postgres_only_after_pinecone_is_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log: list[tuple[str, Any]] = []
    _patch_pinecone_flip(monkeypatch, log)

    outcome = asyncio.run(_flip_once(_FakeEngine(_CHUNK_ROWS, log), _SETTINGS, "uni-x"))

    assert (outcome.flagged, outcome.promoted) == (2, 3)
    assert outcome.metadata_fields == []  # no staged delta -> no metadata change
    assert [entry[0] for entry in log] == [
        "select_for_update",
        "select_delta",
        "flip_to_flagged",
        "flip_to_scraped",
        "pinecone",  # inside the open transaction...
        "commit",  # ...which commits only after Pinecone confirmed
    ]
    assert log[2][1] == [1, 2]
    assert log[3][1] == [3, 4, 5]
    _, statuses, confirm = log[4]
    assert statuses == {1: "flagged", 2: "flagged", 3: "scraped", 4: "scraped", 5: "scraped"}
    assert confirm is True


def test_flip_applies_metadata_delta_in_the_same_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log: list[tuple[str, Any]] = []
    _patch_pinecone_flip(monkeypatch, log)
    engine = _FakeEngine(_CHUNK_ROWS, log, delta_row=dict(_DELTA_ROW), live=dict(_LIVE_ROW))

    outcome = asyncio.run(_flip_once(engine, _SETTINGS, "uni-x"))

    assert outcome.metadata_fields == ["average_tuition_fee_annual_gbp", "min_ielts_required"]
    assert outcome.applied_delta_id == 42
    assert [entry[0] for entry in log] == [
        "select_for_update",
        "select_delta",
        "select_live",
        "update_metadata",  # metadata flips inside the SAME transaction as the chunks
        "stamp_applied",
        "flip_to_flagged",
        "flip_to_scraped",
        "pinecone",
        "commit",
    ]
    update_params = dict(log[3][1])
    assert update_params["average_tuition_fee_annual_gbp"] == 15000
    assert update_params["min_ielts_required"] == 6.5
    assert update_params["master_university_id"] == "uni-x"
    assert log[4][1] == 42  # the applied delta is stamped in the same transaction


def test_flip_parses_json_string_proposed_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    # drivers without a jsonb codec hand proposed_changes back as a string
    log: list[tuple[str, Any]] = []
    _patch_pinecone_flip(monkeypatch, log)
    delta_row = dict(_DELTA_ROW) | {"proposed_changes": json.dumps(_DELTA_ROW["proposed_changes"])}
    engine = _FakeEngine(_CHUNK_ROWS, log, delta_row=delta_row, live=dict(_LIVE_ROW))

    outcome = asyncio.run(_flip_once(engine, _SETTINGS, "uni-x"))

    assert outcome.applied_delta_id == 42


def test_flip_skips_an_already_applied_delta(monkeypatch: pytest.MonkeyPatch) -> None:
    log: list[tuple[str, Any]] = []
    _patch_pinecone_flip(monkeypatch, log)
    delta_row = dict(_DELTA_ROW) | {"applied_at": "2026-07-14T00:00:00"}
    engine = _FakeEngine(_CHUNK_ROWS, log, delta_row=delta_row, live=dict(_LIVE_ROW))

    outcome = asyncio.run(_flip_once(engine, _SETTINGS, "uni-x"))

    assert outcome.metadata_fields == []
    assert outcome.applied_delta_id is None
    assert "update_metadata" not in [entry[0] for entry in log]
    assert log[-1][0] == "commit"  # the chunk flip still happens


def test_flip_rejects_a_stale_delta_and_rolls_everything_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log: list[tuple[str, Any]] = []
    _patch_pinecone_flip(monkeypatch, log)
    live = dict(_LIVE_ROW) | {"min_ielts_required": 7.0}  # changed since the delta was computed
    engine = _FakeEngine(_CHUNK_ROWS, log, delta_row=dict(_DELTA_ROW), live=live)

    with pytest.raises(DeltaConsistencyError, match="stale"):
        asyncio.run(_flip_once(engine, _SETTINGS, "uni-x"))

    kinds = [entry[0] for entry in log]
    assert kinds[-1] == "rollback"
    assert "commit" not in kinds
    assert "update_metadata" not in kinds  # nothing applied
    assert "pinecone" not in kinds  # Pinecone never touched -> nothing to revert


def test_flip_rejects_a_failed_delta_check(monkeypatch: pytest.MonkeyPatch) -> None:
    log: list[tuple[str, Any]] = []
    _patch_pinecone_flip(monkeypatch, log)
    delta_row = dict(_DELTA_ROW) | {"error": "gemini rate limited (429)", "proposed_changes": {}}
    engine = _FakeEngine(_CHUNK_ROWS, log, delta_row=delta_row, live=dict(_LIVE_ROW))

    with pytest.raises(DeltaConsistencyError, match="failed delta check"):
        asyncio.run(_flip_once(engine, _SETTINGS, "uni-x"))

    assert [entry[0] for entry in log][-1] == "rollback"


def test_flip_rolls_back_postgres_when_pinecone_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    log: list[tuple[str, Any]] = []

    def failing_pinecone_flip(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
        raise PineconeFlipError("vector 3 status is 'staging' after the flip")

    monkeypatch.setattr("app.services.cutover._set_pinecone_status_sync", failing_pinecone_flip)
    # a staged delta is present: its apply must roll back together with the chunks
    engine = _FakeEngine(_CHUNK_ROWS, log, delta_row=dict(_DELTA_ROW), live=dict(_LIVE_ROW))

    with pytest.raises(_FlipFailed) as failed:
        asyncio.run(_flip_once(engine, _SETTINGS, "uni-x"))

    kinds = [entry[0] for entry in log]
    assert "update_metadata" in kinds  # the metadata apply was in flight...
    assert kinds[-1] == "rollback"  # ...and rolled back with the chunk flip
    assert "commit" not in kinds
    # the exception carries every touched id so the caller can revert Pinecone
    assert failed.value.statuses == {
        1: "flagged",
        2: "flagged",
        3: "scraped",
        4: "scraped",
        5: "scraped",
    }


# ── _set_pinecone_status_sync: update + fetch-back confirmation ──


class _FakePineconeIndex:
    def __init__(self, stored_status: dict[str, str], drop_ids: set[str] | None = None) -> None:
        self.stored = stored_status  # vector id -> status metadata after update
        self.drop_ids = drop_ids or set()
        self.updates: list[tuple[str, str]] = []
        self.fetched: list[list[str]] = []

    def update(self, id: str, set_metadata: dict[str, str]) -> None:  # noqa: A002 - SDK name
        self.updates.append((id, set_metadata["status"]))
        if id not in self.drop_ids:
            self.stored[id] = set_metadata["status"]

    def fetch(self, ids: list[str]) -> SimpleNamespace:
        self.fetched.append(ids)
        return SimpleNamespace(
            vectors={
                vid: SimpleNamespace(metadata={"status": self.stored[vid]})
                for vid in ids
                if vid in self.stored
            }
        )


def _patch_pinecone(monkeypatch: pytest.MonkeyPatch, index: _FakePineconeIndex) -> None:
    class _FakePinecone:
        def __init__(self, api_key: str) -> None:
            pass

        def Index(self, name: str) -> _FakePineconeIndex:  # noqa: N802 - SDK method name
            return index

    monkeypatch.setattr("app.services.cutover.Pinecone", _FakePinecone)


def _patch_confirm_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []
    monkeypatch.setattr("app.services.cutover.time.sleep", waits.append)
    return waits


def test_pinecone_flip_updates_and_confirms(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _FakePineconeIndex({"1": "scraped", "2": "staging"})
    _patch_pinecone(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    _set_pinecone_status_sync(_SETTINGS, {1: "flagged", 2: "scraped"}, confirm=True)

    assert index.updates == [("1", "flagged"), ("2", "scraped")]
    assert index.fetched == [["1", "2"]]
    assert waits == []  # converged on the first check: no backoff needed


def test_pinecone_flip_tolerates_eventual_consistency(monkeypatch: pytest.MonkeyPatch) -> None:
    # serverless metadata writes lag: fetch-back returns the OLD status for a
    # while after the update — confirmation must poll, not fail instantly
    index = _FakePineconeIndex({"1": "scraped"})
    # updates are recorded but NOT applied to the stored state (the lag)
    index.update = lambda id, set_metadata: index.updates.append((id, set_metadata["status"]))
    original_fetch = index.fetch

    def lagging_fetch(ids: list[str]) -> Any:
        if len(index.fetched) >= 2:  # consistency catches up on the 3rd poll
            for vector_id, status in list(index.updates):
                index.stored[vector_id] = status
        return original_fetch(ids)

    index.fetch = lagging_fetch
    _patch_pinecone(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    _set_pinecone_status_sync(_SETTINGS, {1: "flagged"}, confirm=True)  # must not raise

    assert len(index.fetched) == 3  # polled through the lag
    assert waits == list(cutover.PINECONE_CONFIRM_WAITS_SECONDS[: len(waits)])
    assert len(waits) == 2


def test_pinecone_flip_raises_when_a_vector_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    # the update "succeeds" but the vector never shows up on any fetch-back
    index = _FakePineconeIndex({"1": "scraped"}, drop_ids={"2"})
    _patch_pinecone(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    with pytest.raises(PineconeFlipError, match="missing"):
        _set_pinecone_status_sync(_SETTINGS, {1: "flagged", 2: "scraped"}, confirm=True)

    # every backoff step was exhausted before declaring failure
    assert waits == list(cutover.PINECONE_CONFIRM_WAITS_SECONDS)
    # converged vector 1 stopped being re-checked; only the laggard was polled
    assert index.fetched[-1] == ["2"]


def test_pinecone_flip_raises_when_status_never_sticks(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _FakePineconeIndex({"1": "scraped"})
    original_update = index.update
    index.update = lambda id, set_metadata: original_update(id, {"status": "staging"})
    _patch_pinecone(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    with pytest.raises(PineconeFlipError, match="expected 'flagged'"):
        _set_pinecone_status_sync(_SETTINGS, {1: "flagged"}, confirm=True)

    assert waits == list(cutover.PINECONE_CONFIRM_WAITS_SECONDS)


# ── check_completeness: one issue per unstaged source ──


class _QueryResult:
    def __init__(self, rows: list[Any] | None = None, scalar: int | None = None) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def scalars(self) -> list[Any]:
        return self._rows

    def all(self) -> list[Any]:
        return self._rows

    def mappings(self) -> "_QueryResult":
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar_one(self) -> int:
        assert self._scalar is not None
        return self._scalar


def _completeness_engine(results: dict[Any, _QueryResult]) -> Any:
    class _Conn:
        async def execute(self, stmt: Any, params: dict[str, Any]) -> _QueryResult:
            # unlisted queries (e.g. no staged delta) resolve to an empty result
            return results.get(stmt, _QueryResult())

    class _Engine:
        @asynccontextmanager
        async def connect(self) -> Any:
            yield _Conn()

    return _Engine()


_CLEAN_STAGING = {
    cutover._COUNT_ORPHANED_STAGING: _QueryResult(scalar=0),
    cutover._COUNT_STAGING: _QueryResult(scalar=12),
}


def test_completeness_reports_every_kind_of_gap() -> None:
    engine = _completeness_engine(
        {
            cutover._SELECT_URLS_WITH_SCRAPE_ERROR: _QueryResult(rows=["https://x.ac.uk/apply"]),
            cutover._COUNT_ORPHANED_STAGING: _QueryResult(scalar=4),
            cutover._COUNT_STAGING: _QueryResult(scalar=9),
        }
    )

    issues = asyncio.run(cutover.check_completeness(engine, "uni-x"))

    assert [issue.kind for issue in issues] == [
        "url_scrape_error",
        "orphaned_chunks",
    ]
    assert "https://x.ac.uk/apply" in issues[0].detail
    assert "4 staging chunks" in issues[1].detail


def test_completeness_requires_something_staged() -> None:
    engine = _completeness_engine(
        {
            cutover._SELECT_URLS_WITH_SCRAPE_ERROR: _QueryResult(rows=[]),
            cutover._COUNT_ORPHANED_STAGING: _QueryResult(scalar=0),
            cutover._COUNT_STAGING: _QueryResult(scalar=0),
        }
    )

    issues = asyncio.run(cutover.check_completeness(engine, "uni-x"))

    assert [issue.kind for issue in issues] == ["nothing_staged"]


def test_completeness_allows_a_partial_staging_batch() -> None:
    # a selective scrape stages only SOME sources: that is not an issue — the
    # per-source flip leaves unstaged sources' live content untouched, so a
    # selective scrape can complete a cutover on its own
    engine = _completeness_engine(
        {
            cutover._SELECT_URLS_WITH_SCRAPE_ERROR: _QueryResult(rows=[]),
            cutover._COUNT_ORPHANED_STAGING: _QueryResult(scalar=0),
            cutover._COUNT_STAGING: _QueryResult(scalar=3),  # one URL's worth
        }
    )

    assert asyncio.run(cutover.check_completeness(engine, "uni-x")) == []


def test_completeness_passes_with_fully_staged_sources_and_no_delta() -> None:
    engine = _completeness_engine(dict(_CLEAN_STAGING))

    assert asyncio.run(cutover.check_completeness(engine, "uni-x")) == []


def test_completeness_flags_a_failed_delta_check() -> None:
    engine = _completeness_engine(
        dict(_CLEAN_STAGING)
        | {
            cutover._SELECT_NEWEST_DELTA: _QueryResult(
                rows=[
                    {
                        "id": 42,
                        "proposed_changes": {},
                        "error": "gemini rate limited (429)",
                        "applied_at": None,
                    }
                ]
            ),
        }
    )

    issues = asyncio.run(cutover.check_completeness(engine, "uni-x"))

    assert [issue.kind for issue in issues] == ["delta_check_failed"]
    assert "re-scrape" in issues[0].detail


def test_completeness_flags_a_stale_delta() -> None:
    engine = _completeness_engine(
        dict(_CLEAN_STAGING)
        | {
            cutover._SELECT_NEWEST_DELTA: _QueryResult(rows=[dict(_DELTA_ROW)]),
            cutover._SELECT_LIVE_METADATA: _QueryResult(
                # min_ielts_required changed since the delta was computed
                rows=[dict(_LIVE_ROW) | {"min_ielts_required": 7.0}]
            ),
        }
    )

    issues = asyncio.run(cutover.check_completeness(engine, "uni-x"))

    assert [issue.kind for issue in issues] == ["stale_delta"]
    assert "min_ielts_required" in issues[0].detail


def test_completeness_accepts_an_applicable_delta() -> None:
    engine = _completeness_engine(
        dict(_CLEAN_STAGING)
        | {
            cutover._SELECT_NEWEST_DELTA: _QueryResult(rows=[dict(_DELTA_ROW)]),
            cutover._SELECT_LIVE_METADATA: _QueryResult(rows=[dict(_LIVE_ROW)]),
        }
    )

    assert asyncio.run(cutover.check_completeness(engine, "uni-x")) == []


def test_completeness_ignores_an_already_applied_delta() -> None:
    engine = _completeness_engine(
        dict(_CLEAN_STAGING)
        | {
            cutover._SELECT_NEWEST_DELTA: _QueryResult(
                rows=[dict(_DELTA_ROW) | {"applied_at": "2026-07-14T00:00:00"}]
            ),
        }
    )

    assert asyncio.run(cutover.check_completeness(engine, "uni-x")) == []


# ── check_and_heal_consistency: PG is the source of truth ──


class _SyncStateEngine:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows
        self.orphaned: list[int] | None = None

    def _conn(self) -> Any:
        engine = self

        class _Conn:
            async def execute(self, stmt: Any, params: dict[str, Any]) -> _QueryResult:
                if stmt is cutover._SELECT_CHUNK_SYNC_STATE:
                    return _QueryResult(rows=engine.rows)
                if stmt is cutover._MARK_CHUNKS_ORPHANED:
                    engine.orphaned = params["chunk_ids"]
                    return _QueryResult()
                raise AssertionError(f"unexpected statement: {stmt}")

        return _Conn()

    @asynccontextmanager
    async def connect(self) -> Any:
        yield self._conn()

    @asynccontextmanager
    async def begin(self) -> Any:
        yield self._conn()


def _chunk_row(chunk_id: int, status: str, pinecone_status: str = "synced") -> SimpleNamespace:
    return SimpleNamespace(chunk_id=chunk_id, status=status, pinecone_status=pinecone_status)


def _patch_consistency_pinecone(
    monkeypatch: pytest.MonkeyPatch, vector_statuses: dict[int, str | None]
) -> dict[str, Any]:
    calls: dict[str, Any] = {"fetched_ids": None, "healed": None}

    def fake_fetch(settings: Settings, chunk_ids: list[int]) -> dict[int, str | None]:
        calls["fetched_ids"] = list(chunk_ids)
        return {chunk_id: vector_statuses[chunk_id] for chunk_id in chunk_ids}

    def fake_set(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
        calls["healed"] = (statuses, confirm)

    monkeypatch.setattr("app.services.cutover._fetch_vector_statuses_sync", fake_fetch)
    monkeypatch.setattr("app.services.cutover._set_pinecone_status_sync", fake_set)
    return calls


def test_consistency_reports_clean_when_all_statuses_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _SyncStateEngine([_chunk_row(1, "scraped"), _chunk_row(2, "staging")])
    calls = _patch_consistency_pinecone(monkeypatch, {1: "scraped", 2: "staging"})

    report = asyncio.run(cutover.check_and_heal_consistency(engine, _SETTINGS, "uni-x"))

    assert report.checked_vectors == 2
    assert report.drifted_healed == 0
    assert report.missing_live_chunk_ids == []
    assert calls["healed"] is None  # nothing rewritten when nothing drifted


def test_consistency_heals_drifted_vectors_to_pg_truth(monkeypatch: pytest.MonkeyPatch) -> None:
    # the killed-mid-flip scenario: PG rolled back to 'scraped', Pinecone kept 'flagged'
    engine = _SyncStateEngine(
        [_chunk_row(1, "scraped"), _chunk_row(2, "scraped"), _chunk_row(3, "staging")]
    )
    calls = _patch_consistency_pinecone(monkeypatch, {1: "flagged", 2: "scraped", 3: "staging"})

    report = asyncio.run(cutover.check_and_heal_consistency(engine, _SETTINGS, "uni-x"))

    assert report.drifted_healed == 1
    healed_statuses, confirmed = calls["healed"]
    assert healed_statuses == {1: "scraped"}  # rewritten to what Postgres says
    assert confirmed is True  # heal is fetch-back confirmed like the flip itself


def test_consistency_marks_missing_staging_vectors_orphaned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _SyncStateEngine([_chunk_row(1, "scraped"), _chunk_row(2, "staging")])
    _patch_consistency_pinecone(monkeypatch, {1: "scraped", 2: None})

    report = asyncio.run(cutover.check_and_heal_consistency(engine, _SETTINGS, "uni-x"))

    assert report.missing_staging_marked_orphaned == 1
    assert engine.orphaned == [2]  # downgraded so completeness blocks with re-scrape guidance
    assert report.missing_live_chunk_ids == []


def test_consistency_reports_missing_live_vectors_as_unhealable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _SyncStateEngine([_chunk_row(1, "scraped"), _chunk_row(2, "flagged")])
    calls = _patch_consistency_pinecone(monkeypatch, {1: None, 2: None})

    report = asyncio.run(cutover.check_and_heal_consistency(engine, _SETTINGS, "uni-x"))

    assert sorted(report.missing_live_chunk_ids) == [1, 2]
    assert engine.orphaned is None
    assert calls["healed"] is None


def test_consistency_skips_known_orphaned_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _SyncStateEngine(
        [_chunk_row(1, "staging", pinecone_status="orphaned"), _chunk_row(2, "staging")]
    )
    calls = _patch_consistency_pinecone(monkeypatch, {2: "staging"})

    report = asyncio.run(cutover.check_and_heal_consistency(engine, _SETTINGS, "uni-x"))

    assert calls["fetched_ids"] == [2]  # already-orphaned chunks are not re-checked
    assert report.checked_vectors == 1


# ── run_cutover orchestration: gating, retries, revert ──


def _patch_run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    issues: list[CompletenessIssue] | None = None,
    flip_failures: list[Exception] | None = None,
    revert_error: Exception | None = None,
    consistency: cutover.ConsistencyReport | None = None,
    consistency_raises: Exception | None = None,
) -> dict[str, Any]:
    calls: dict[str, Any] = {"flips": 0, "reverts": [], "waits": [], "consistency_checks": 0}
    failures = list(flip_failures or [])

    async def fake_completeness(engine: object, university_id: str) -> list[CompletenessIssue]:
        return list(issues or [])

    async def fake_consistency(
        engine: object, settings: Settings, university_id: str
    ) -> cutover.ConsistencyReport:
        calls["consistency_checks"] += 1
        if consistency_raises is not None:
            raise consistency_raises
        return consistency or cutover.ConsistencyReport(checked_vectors=5)

    async def fake_flip(engine: object, settings: Settings, university_id: str) -> FlipOutcome:
        calls["flips"] += 1
        if failures:
            raise failures.pop(0)
        return FlipOutcome(
            flagged=2,
            promoted=3,
            metadata_fields=["average_tuition_fee_annual_gbp"],
            applied_delta_id=42,
        )

    async def fake_revert(settings: Settings, statuses: dict[int, str]) -> Exception | None:
        calls["reverts"].append(statuses)
        return revert_error

    async def fake_sleep(seconds: float) -> None:
        calls["waits"].append(seconds)

    monkeypatch.setattr("app.services.cutover.check_completeness", fake_completeness)
    monkeypatch.setattr("app.services.cutover.check_and_heal_consistency", fake_consistency)
    monkeypatch.setattr("app.services.cutover._flip_once", fake_flip)
    monkeypatch.setattr("app.services.cutover._revert_pinecone", fake_revert)
    monkeypatch.setattr("app.services.cutover.asyncio.sleep", fake_sleep)
    return calls


def _run(verify_consistency: bool = False) -> CutoverReport:
    return asyncio.run(
        run_cutover(None, _SETTINGS, "uni-x", verify_consistency=verify_consistency)  # type: ignore[arg-type]
    )


def test_cutover_requires_pinecone_configuration() -> None:
    with pytest.raises(CutoverNotConfiguredError):
        # explicit "" so the developer's real .env can't leak a key into the test
        asyncio.run(run_cutover(None, Settings(pinecone_api_key=""), "uni-x"))  # type: ignore[arg-type]


def test_cutover_blocks_on_completeness_issues(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_run(
        monkeypatch,
        issues=[
            CompletenessIssue(
                kind="url_scrape_error",
                detail="whitelisted url 'https://x.ac.uk/fees' failed its last scrape",
            )
        ],
    )

    report = _run()

    assert report.success is False
    assert report.completeness_passed is False
    assert report.issues[0].kind == "url_scrape_error"
    assert calls["flips"] == 0  # nothing may be flipped on an incomplete staging set


def test_cutover_succeeds_first_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_run(monkeypatch)

    report = _run()

    assert report.success is True
    assert report.attempts == 1
    assert (report.flagged_chunks, report.promoted_chunks) == (2, 3)
    # the report says which metadata went live together with the chunks
    assert report.metadata_fields_applied == ["average_tuition_fee_annual_gbp"]
    assert report.applied_delta_id == 42
    assert calls["reverts"] == []


def test_cutover_delta_inconsistency_fails_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_run(
        monkeypatch,
        flip_failures=[DeltaConsistencyError("staged delta is stale for ['min_ielts_required']")],
    )

    report = _run()

    assert report.success is False
    assert report.attempts == 1
    assert calls["flips"] == 1  # a stale delta needs review, not retries
    assert calls["reverts"] == []  # Pinecone was never touched
    assert "nothing was flipped" in (report.error or "")
    assert report.metadata_fields_applied == []


def test_cutover_reverts_and_retries_up_to_three_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statuses = {1: "flagged", 3: "scraped"}
    calls = _patch_run(
        monkeypatch,
        flip_failures=[
            _FlipFailed(PineconeFlipError("blip 1"), dict(statuses)),
            _FlipFailed(PineconeFlipError("blip 2"), dict(statuses)),
        ],
    )

    report = _run()

    assert report.success is True
    assert report.attempts == 3
    assert calls["flips"] == 3
    assert calls["reverts"] == [statuses, statuses]  # every failed flip was reverted
    assert calls["waits"] == list(cutover.CUTOVER_RETRY_WAITS_SECONDS)


def test_cutover_gives_up_after_three_failed_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    statuses = {1: "flagged"}
    calls = _patch_run(
        monkeypatch,
        flip_failures=[
            _FlipFailed(PineconeFlipError(f"down {i}"), dict(statuses))
            for i in range(CUTOVER_MAX_ATTEMPTS)
        ],
    )

    report = _run()

    assert report.success is False
    assert report.attempts == CUTOVER_MAX_ATTEMPTS
    assert calls["flips"] == CUTOVER_MAX_ATTEMPTS
    assert len(calls["reverts"]) == CUTOVER_MAX_ATTEMPTS  # fully reverted every time
    assert "after 3 attempts" in (report.error or "")


def test_cutover_stops_immediately_when_revert_also_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_run(
        monkeypatch,
        flip_failures=[
            _FlipFailed(PineconeFlipError("down"), {1: "flagged"}),
        ],
        revert_error=RuntimeError("still down"),
    )

    report = _run()

    assert report.success is False
    assert report.attempts == 1
    assert calls["flips"] == 1  # no retry on top of an unreconciled Pinecone state
    assert "reconcile Pinecone automatically" in (report.error or "")


def test_cutover_retries_postgres_failures_without_pinecone_revert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_run(monkeypatch, flip_failures=[RuntimeError("deadlock detected")])

    report = _run()

    assert report.success is True
    assert report.attempts == 2
    assert calls["reverts"] == []  # Pinecone was never touched, nothing to revert


def test_cutover_skips_consistency_check_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_run(monkeypatch)

    report = _run()

    assert calls["consistency_checks"] == 0
    assert report.consistency is None


def test_cutover_after_stale_takeover_heals_then_flips(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_run(
        monkeypatch,
        consistency=cutover.ConsistencyReport(checked_vectors=1148, drifted_healed=17),
    )

    report = _run(verify_consistency=True)

    assert calls["consistency_checks"] == 1
    assert report.success is True
    assert report.consistency is not None
    assert report.consistency.drifted_healed == 17  # the heal is reported, never silent


def test_cutover_reports_a_failed_consistency_scan_instead_of_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_run(monkeypatch, consistency_raises=TimeoutError("The read operation timed out"))

    report = _run(verify_consistency=True)  # must NOT raise — the observed raw-crash path

    assert report.success is False
    assert calls["flips"] == 0  # scan failed before anything could flip
    assert "consistency check failed before any flip" in (report.error or "")
    assert "timed out" in (report.error or "")
    assert "re-trigger" in (report.error or "")


def test_cutover_blocks_on_unhealable_missing_live_vectors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_run(
        monkeypatch,
        consistency=cutover.ConsistencyReport(checked_vectors=100, missing_live_chunk_ids=[7, 9]),
    )

    report = _run(verify_consistency=True)

    assert report.success is False
    assert calls["flips"] == 0  # nothing may flip over unhealable drift
    assert [issue.kind for issue in report.issues] == ["missing_vectors"]
    assert "re-embed or purge" in report.issues[0].detail
    assert report.consistency is not None
    assert report.consistency.missing_live_chunk_ids == [7, 9]


# ── enqueue endpoint: dual per-university lock ──


def _patch_cutover_locks(
    monkeypatch: pytest.MonkeyPatch,
    *,
    cutover_held_by: str | None = None,
    scrape_held_by: str | None = None,
    holder_alive: bool = True,
) -> dict[str, Any]:
    """Redis-faithful lock fake: acquire fails while held, release frees for the owner."""
    held = {"cutover": cutover_held_by, "scrape": scrape_held_by}
    calls: dict[str, Any] = {"acquired": [], "released": [], "held": held}

    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_acquire(
        redis: object, university_id: str, task_id: str, kind: str = "scrape"
    ) -> bool:
        calls["acquired"].append((university_id, task_id, kind))
        if held[kind] is None:
            held[kind] = task_id
            return True
        return False

    async def fake_holder(redis: object, university_id: str, kind: str = "scrape") -> str | None:
        return held[kind]

    async def fake_release(
        redis: object, university_id: str, task_id: str, kind: str = "scrape"
    ) -> None:
        calls["released"].append((university_id, task_id, kind))
        if held[kind] == task_id:
            held[kind] = None

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.scrape_lock.acquire", fake_acquire)
    monkeypatch.setattr("app.services.scrape_lock.holder", fake_holder)
    monkeypatch.setattr("app.services.scrape_lock.release", fake_release)
    # never let route tests hit the real Celery inspect (it needs a live broker)
    monkeypatch.setattr("app.api.routes.universities.task_is_alive", lambda task_id: holder_alive)
    return calls


def test_enqueue_cutover_takes_both_locks_and_returns_202(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_cutover_locks(monkeypatch)
    enqueued: dict[str, Any] = {}

    def fake_apply_async(
        args: list[str], task_id: str, kwargs: dict[str, Any] | None = None
    ) -> SimpleNamespace:
        enqueued["args"] = args
        enqueued["kwargs"] = kwargs
        enqueued["task_id"] = task_id
        return SimpleNamespace(id=task_id)

    monkeypatch.setattr(
        "app.api.routes.universities.cutover_university.apply_async", fake_apply_async
    )

    with TestClient(app) as client:
        response = client.post("/universities/uni-x/cutover")

    assert response.status_code == 202
    body = response.json()
    task_id = body["task_id"]
    assert body["stale_lock_takeover"] is False
    assert enqueued["args"] == ["uni-x"]
    assert enqueued["kwargs"] == {"verify_consistency": False}
    assert calls["acquired"] == [("uni-x", task_id, "cutover"), ("uni-x", task_id, "scrape")]
    assert calls["released"] == []  # the worker releases, not the endpoint


def test_enqueue_cutover_409_when_cutover_already_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_cutover_locks(monkeypatch, cutover_held_by="task-inflight-cutover", holder_alive=True)

    def fake_apply_async(*args: object, **kwargs: object) -> SimpleNamespace:
        raise AssertionError("must not enqueue while a cutover is in flight")

    monkeypatch.setattr(
        "app.api.routes.universities.cutover_university.apply_async", fake_apply_async
    )

    with TestClient(app) as client:
        response = client.post("/universities/uni-x/cutover")

    assert response.status_code == 409
    assert "task-inflight-cutover" in response.json()["detail"]


def test_enqueue_cutover_takes_over_stale_locks_of_a_dead_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the crash scenario: a previous cutover died mid-flip holding both locks
    calls = _patch_cutover_locks(
        monkeypatch,
        cutover_held_by="task-dead",
        scrape_held_by="task-dead",
        holder_alive=False,
    )
    enqueued: dict[str, Any] = {}

    def fake_apply_async(
        args: list[str], task_id: str, kwargs: dict[str, Any] | None = None
    ) -> SimpleNamespace:
        enqueued["kwargs"] = kwargs
        return SimpleNamespace(id=task_id)

    monkeypatch.setattr(
        "app.api.routes.universities.cutover_university.apply_async", fake_apply_async
    )

    with TestClient(app) as client:
        response = client.post("/universities/uni-x/cutover")

    assert response.status_code == 202
    body = response.json()
    assert body["stale_lock_takeover"] is True
    # the worker is told to reconcile PG-vs-Pinecone before flipping
    assert enqueued["kwargs"] == {"verify_consistency": True}
    # the dead task's locks were released via compare-and-delete, then re-acquired
    assert ("uni-x", "task-dead", "cutover") in calls["released"]
    assert ("uni-x", "task-dead", "scrape") in calls["released"]
    assert calls["held"]["cutover"] == body["task_id"]
    assert calls["held"]["scrape"] == body["task_id"]


def test_enqueue_cutover_409_when_scrape_running_releases_cutover_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_cutover_locks(
        monkeypatch, scrape_held_by="task-inflight-scrape", holder_alive=True
    )

    def fake_apply_async(*args: object, **kwargs: object) -> SimpleNamespace:
        raise AssertionError("must not enqueue while a scrape is in flight")

    monkeypatch.setattr(
        "app.api.routes.universities.cutover_university.apply_async", fake_apply_async
    )

    with TestClient(app) as client:
        response = client.post("/universities/uni-x/cutover")

    assert response.status_code == 409
    assert "task-inflight-scrape" in response.json()["detail"]
    # the half-taken lock pair must not deadlock future cutovers
    assert [kind for _, _, kind in calls["released"]] == ["cutover"]
    assert calls["held"]["cutover"] is None


def test_enqueue_cutover_releases_both_locks_when_enqueue_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_cutover_locks(monkeypatch)

    def fake_apply_async(*args: object, **kwargs: object) -> SimpleNamespace:
        raise RuntimeError("broker down")

    monkeypatch.setattr(
        "app.api.routes.universities.cutover_university.apply_async", fake_apply_async
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/universities/uni-x/cutover")

    assert response.status_code == 500
    assert [kind for _, _, kind in calls["released"]] == ["cutover", "scrape"]


def test_enqueue_cutover_unknown_university_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return False

    async def fake_acquire(*args: object, **kwargs: object) -> bool:
        raise AssertionError("must not touch the lock for an unknown university")

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.scrape_lock.acquire", fake_acquire)

    with TestClient(app) as client:
        response = client.post("/universities/uni-missing/cutover")

    assert response.status_code == 404
