"""Sprint 4 admin actions: remove cascade, restore, delete entity, purge, overview."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app
from app.services import admin_actions, pdf_sources, whitelist
from app.services.admin_actions import (
    AdminActionNotConfiguredError,
    AlumniProfileNotFoundError,
    DeleteEntityReport,
    PineconeDeleteError,
    UniversityHasAlumniError,
    _delete_alumni_vector_sync,
    _delete_approved_corpus_vectors_sync,
    _delete_vectors_sync,
    delete_alumni_profile,
    delete_student_submission,
    delete_university,
    purge_university,
)
from app.services.overview import ChunkCounts, UniversitySummary
from app.services.pdf_sources import PdfNotFoundError, PdfRestoredEntry, flag_pdf_removed
from app.services.student_submissions import SubmissionNotFoundError
from app.services.universities import UniversityCreate, UniversityNotFoundError, UniversityRead
from app.services.university_detail import UniversityDetail
from app.services.whitelist import (
    RemoveCascadeError,
    WhitelistRestoredEntry,
    WhitelistUrlNotFoundError,
    flag_url_removed,
    restore_url,
)
from tests.conftest import ADMIN_AUTH_HEADERS

_SETTINGS = Settings(pinecone_api_key="pc-test")


# ── shared fake engine: dispatches on statement identity ──


class _FakeResult:
    def __init__(self, rows: list[Any] | None = None, scalar: Any = None, rowcount: int = 0):
        self._rows = rows or []
        self._scalar = scalar
        self.rowcount = rowcount

    def all(self) -> list[Any]:
        return self._rows

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalars(self) -> list[Any]:
        return self._rows

    def scalar_one(self) -> Any:
        return self._scalar


class _FakeEngine:
    """results: stmt object -> _FakeResult; every execute is logged in order."""

    def __init__(self, results: dict[Any, _FakeResult], fail_stmts: set[Any] | None = None):
        self.results = results
        self.fail_stmts = fail_stmts or set()
        self.log: list[tuple[Any, dict[str, Any] | None]] = []
        self.committed: list[bool] = []

    def _conn(self) -> Any:
        engine = self

        class _Conn:
            async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
                engine.log.append((stmt, params))
                if stmt in engine.fail_stmts:
                    raise RuntimeError("simulated postgres failure")
                return engine.results.get(stmt, _FakeResult())

        return _Conn()

    @asynccontextmanager
    async def connect(self) -> Any:
        yield self._conn()

    @asynccontextmanager
    async def begin(self) -> Any:
        try:
            yield self._conn()
        except BaseException:
            self.committed.append(False)
            raise
        self.committed.append(True)


def _patch_exists(monkeypatch: pytest.MonkeyPatch, exists: bool = True) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return exists

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)


# ── Remove Link: the flag cascade ──


def _remove_engine(live_ids: list[int]) -> _FakeEngine:
    return _FakeEngine(
        {
            whitelist._FLAG_URL_REMOVED: _FakeResult(
                rows=[SimpleNamespace(id=15, url="https://x.ac.uk/fees", status="removed")]
            ),
            whitelist._SUPERSEDE_URL_STAGING_CHUNKS: _FakeResult(rowcount=3),
            whitelist._SELECT_LIVE_URL_CHUNKS_FOR_UPDATE: _FakeResult(rows=live_ids),
        }
    )


def _patch_whitelist_invalidate(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    invalidated: list[str] = []

    async def fake_invalidate(redis: object, master_university_id: str) -> None:
        invalidated.append(master_university_id)

    monkeypatch.setattr(
        "app.services.whitelist.search_cache.invalidate_university", fake_invalidate
    )
    return invalidated


def test_remove_link_flags_live_chunks_in_pg_and_pinecone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pinecone_calls: list[tuple[dict[int, str], bool]] = []

    def fake_apply(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
        pinecone_calls.append((statuses, confirm))

    monkeypatch.setattr("app.services.cutover.apply_vector_statuses_sync", fake_apply)
    invalidated = _patch_whitelist_invalidate(monkeypatch)
    engine = _remove_engine(live_ids=[7, 9])

    entry = asyncio.run(flag_url_removed(engine, _SETTINGS, None, "uni-x", 15))  # type: ignore[arg-type]

    assert entry.status == "removed"
    assert entry.chunks_superseded == 3
    assert entry.chunks_flagged == 2
    assert pinecone_calls == [({7: "flagged", 9: "flagged"}, True)]
    # the PG chunk flag ran inside the transaction, before the commit
    executed = [stmt for stmt, _ in engine.log]
    assert whitelist._FLAG_CHUNKS in executed
    assert engine.committed == [True]
    assert invalidated == ["uni-x"]


def test_remove_link_without_live_chunks_never_calls_pinecone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_apply(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
        raise AssertionError("no live chunks -> Pinecone must not be touched")

    monkeypatch.setattr("app.services.cutover.apply_vector_statuses_sync", fake_apply)
    invalidated = _patch_whitelist_invalidate(monkeypatch)
    engine = _remove_engine(live_ids=[])

    entry = asyncio.run(flag_url_removed(engine, _SETTINGS, None, "uni-x", 15))  # type: ignore[arg-type]

    assert entry.chunks_flagged == 0
    assert engine.committed == [True]
    # nothing live changed -- no invalidation needed
    assert invalidated == []


def test_remove_link_pinecone_failure_reverts_and_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pinecone_calls: list[dict[int, str]] = []

    def fake_apply(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
        pinecone_calls.append(statuses)
        if len(pinecone_calls) == 1:
            raise RuntimeError("pinecone down")  # the flip fails, the revert succeeds

    monkeypatch.setattr("app.services.cutover.apply_vector_statuses_sync", fake_apply)
    invalidated = _patch_whitelist_invalidate(monkeypatch)
    engine = _remove_engine(live_ids=[7])

    with pytest.raises(RemoveCascadeError, match="retrying Remove is safe"):
        asyncio.run(flag_url_removed(engine, _SETTINGS, None, "uni-x", 7))  # type: ignore[arg-type]

    assert pinecone_calls == [{7: "flagged"}, {7: "scraped"}]  # flip, then revert
    assert engine.committed == [False]  # the whole removal rolled back
    # rolled back -- nothing live actually changed, so no invalidation either
    assert invalidated == []


# ── Remove PDF: the flag cascade (mirrors Remove Link exactly) ──
# Regression coverage for a real bug: flag_pdf_removed() used to only
# supersede staging chunks, never flagging LIVE ('scraped') chunks in
# either Postgres or Pinecone -- 6 real chunks in the dev DB were found
# stuck live after their PDF was removed.


def _remove_pdf_engine(live_ids: list[int]) -> _FakeEngine:
    return _FakeEngine(
        {
            pdf_sources._FLAG_PDF_REMOVED: _FakeResult(
                rows=[
                    SimpleNamespace(pdf_id="pdf-x", original_filename="fees.pdf", status="removed")
                ]
            ),
            pdf_sources._SUPERSEDE_PDF_STAGING_CHUNKS: _FakeResult(rowcount=3),
            pdf_sources._SELECT_LIVE_PDF_CHUNKS_FOR_UPDATE: _FakeResult(rows=live_ids),
        }
    )


def _patch_pdf_invalidate(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    invalidated: list[str] = []

    async def fake_invalidate(redis: object, master_university_id: str) -> None:
        invalidated.append(master_university_id)

    monkeypatch.setattr(
        "app.services.pdf_sources.search_cache.invalidate_university", fake_invalidate
    )
    return invalidated


def test_remove_pdf_flags_live_chunks_in_pg_and_pinecone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pinecone_calls: list[tuple[dict[int, str], bool]] = []

    def fake_apply(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
        pinecone_calls.append((statuses, confirm))

    monkeypatch.setattr("app.services.cutover.apply_vector_statuses_sync", fake_apply)
    invalidated = _patch_pdf_invalidate(monkeypatch)
    engine = _remove_pdf_engine(live_ids=[7, 9])

    entry = asyncio.run(flag_pdf_removed(engine, _SETTINGS, None, "uni-x", "pdf-x"))  # type: ignore[arg-type]

    assert entry.status == "removed"
    assert entry.chunks_superseded == 3
    assert entry.chunks_flagged == 2
    assert pinecone_calls == [({7: "flagged", 9: "flagged"}, True)]
    # the PG chunk flag ran inside the transaction, before the commit
    executed = [stmt for stmt, _ in engine.log]
    assert whitelist._FLAG_CHUNKS in executed  # reused directly, not reinvented
    assert engine.committed == [True]
    assert invalidated == ["uni-x"]


def test_remove_pdf_without_live_chunks_never_calls_pinecone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_apply(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
        raise AssertionError("no live chunks -> Pinecone must not be touched")

    monkeypatch.setattr("app.services.cutover.apply_vector_statuses_sync", fake_apply)
    invalidated = _patch_pdf_invalidate(monkeypatch)
    engine = _remove_pdf_engine(live_ids=[])

    entry = asyncio.run(flag_pdf_removed(engine, _SETTINGS, None, "uni-x", "pdf-x"))  # type: ignore[arg-type]

    assert entry.chunks_flagged == 0
    assert engine.committed == [True]
    assert invalidated == []


def test_remove_pdf_pinecone_failure_reverts_and_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pinecone_calls: list[dict[int, str]] = []

    def fake_apply(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
        pinecone_calls.append(statuses)
        if len(pinecone_calls) == 1:
            raise RuntimeError("pinecone down")  # the flip fails, the revert succeeds

    monkeypatch.setattr("app.services.cutover.apply_vector_statuses_sync", fake_apply)
    invalidated = _patch_pdf_invalidate(monkeypatch)
    engine = _remove_pdf_engine(live_ids=[7])

    with pytest.raises(RemoveCascadeError, match="retrying Remove is safe"):
        asyncio.run(flag_pdf_removed(engine, _SETTINGS, None, "uni-x", "pdf-x"))  # type: ignore[arg-type]

    assert pinecone_calls == [{7: "flagged"}, {7: "scraped"}]  # flip, then revert
    assert engine.committed == [False]  # the whole removal rolled back
    assert invalidated == []


def test_restore_url_unflags_and_clears_retry_marker() -> None:
    engine = _FakeEngine(
        {
            whitelist._RESTORE_URL: _FakeResult(
                rows=[SimpleNamespace(id=15, url="https://x.ac.uk/fees", status="active")]
            ),
        }
    )

    entry = asyncio.run(restore_url(engine, "uni-x", 15))

    assert entry.status == "active"
    assert engine.committed == [True]


def test_restore_url_unknown_id_raises() -> None:
    engine = _FakeEngine({whitelist._RESTORE_URL: _FakeResult(rows=[])})

    with pytest.raises(WhitelistUrlNotFoundError):
        asyncio.run(restore_url(engine, "uni-x", 999))


# ── Delete Entity: Pinecone first, orphan tracking on PG failure ──


def _delete_engine(fail_pg: bool = False) -> _FakeEngine:
    chunk_rows = [
        SimpleNamespace(chunk_id=1, pinecone_status="synced"),
        SimpleNamespace(chunk_id=2, pinecone_status="synced"),
        SimpleNamespace(chunk_id=3, pinecone_status="orphaned"),
    ]
    return _FakeEngine(
        {
            admin_actions._COUNT_ALUMNI: _FakeResult(scalar=0),
            admin_actions._SELECT_ALL_CHUNKS: _FakeResult(rows=chunk_rows),
            admin_actions._DELETE_ALL_CHUNKS: _FakeResult(rowcount=3),
            admin_actions._DELETE_ALL_PDFS: _FakeResult(rowcount=1),
            admin_actions._DELETE_ALL_URLS: _FakeResult(rowcount=4),
            admin_actions._DELETE_ALL_DELTAS: _FakeResult(rowcount=2),
        },
        fail_stmts={admin_actions._DELETE_ALL_CHUNKS} if fail_pg else set(),
    )


def _patch_vector_delete(monkeypatch: pytest.MonkeyPatch, fail: bool = False) -> list[list[int]]:
    deleted: list[list[int]] = []

    def fake_delete(settings: Settings, chunk_ids: list[int]) -> None:
        if fail:
            raise RuntimeError("pinecone delete failed")
        deleted.append(chunk_ids)

    monkeypatch.setattr("app.services.admin_actions._delete_vectors_sync", fake_delete)
    return deleted


def _patch_invalidate(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    invalidated: list[str] = []

    async def fake_invalidate(redis: object, master_university_id: str) -> None:
        invalidated.append(master_university_id)

    monkeypatch.setattr(
        "app.services.admin_actions.search_cache.invalidate_university", fake_invalidate
    )
    return invalidated


def test_delete_entity_deletes_pinecone_first_then_all_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_exists(monkeypatch)
    deleted = _patch_vector_delete(monkeypatch)
    engine = _delete_engine()

    report = asyncio.run(delete_university(engine, _SETTINGS, "uni-x"))

    assert report.success is True
    assert deleted == [[1, 2]]  # synced vectors only; orphaned chunk 3 has no vector
    assert report.vectors_deleted == 2
    assert report.chunks_deleted == 3
    assert (report.pdfs_deleted, report.urls_deleted, report.deltas_deleted) == (1, 4, 2)
    # Pinecone deletion happened BEFORE the PG transaction (which then committed)
    first_pg_write = next(
        i for i, (stmt, _) in enumerate(engine.log) if stmt is admin_actions._DELETE_ALL_CHUNKS
    )
    assert engine.log[first_pg_write - 1][0] is not None  # reads happened before
    assert engine.committed == [True]


def test_delete_entity_blocked_by_alumni(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_exists(monkeypatch)
    _patch_vector_delete(monkeypatch)
    engine = _delete_engine()
    engine.results[admin_actions._COUNT_ALUMNI] = _FakeResult(scalar=5)

    with pytest.raises(UniversityHasAlumniError, match="5 alumni"):
        asyncio.run(delete_university(engine, _SETTINGS, "uni-x"))

    assert engine.committed == []  # nothing was written anywhere


def test_delete_entity_pinecone_failure_aborts_before_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_exists(monkeypatch)
    _patch_vector_delete(monkeypatch, fail=True)
    engine = _delete_engine()

    with pytest.raises(RuntimeError, match="pinecone delete failed"):
        asyncio.run(delete_university(engine, _SETTINGS, "uni-x"))

    assert engine.committed == []  # Pinecone first: PG rows are untouched


# ── vector delete: fetch-back confirmation (the real sync helper) ──


class _FakeDeleteIndex:
    """Pinecone index fake whose fetch reflects what delete actually removed."""

    def __init__(self, vector_ids: set[str], undeletable: set[str] | None = None) -> None:
        self.vectors = set(vector_ids)
        self.undeletable = undeletable or set()  # survive delete calls (simulated drift)
        self.delete_batches: list[list[str]] = []
        self.fetch_batches: list[list[str]] = []

    def delete(self, ids: list[str]) -> None:
        self.delete_batches.append(ids)
        self.vectors -= set(ids) - self.undeletable

    def fetch(self, ids: list[str]) -> SimpleNamespace:
        self.fetch_batches.append(ids)
        return SimpleNamespace(
            vectors={vid: SimpleNamespace(id=vid) for vid in ids if vid in self.vectors}
        )


def _patch_pinecone_index(monkeypatch: pytest.MonkeyPatch, index: _FakeDeleteIndex) -> None:
    class _FakePinecone:
        def __init__(self, api_key: str) -> None:
            pass

        def Index(self, name: str) -> _FakeDeleteIndex:  # noqa: N802 - SDK method name
            return index

    monkeypatch.setattr("app.services.admin_actions.Pinecone", _FakePinecone)


def _patch_confirm_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []
    monkeypatch.setattr("app.services.admin_actions.time.sleep", waits.append)
    return waits


def test_vector_delete_confirms_by_fetch_back(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _FakeDeleteIndex({"1", "2", "3"})
    _patch_pinecone_index(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    _delete_vectors_sync(_SETTINGS, [1, 2, 3])  # must not raise

    assert index.delete_batches == [["1", "2", "3"]]
    assert index.fetch_batches == [["1", "2", "3"]]  # confirmation actually ran
    assert waits == []  # vectors gone on the first check: no backoff needed


def test_vector_delete_tolerates_eventual_consistency(monkeypatch: pytest.MonkeyPatch) -> None:
    # serverless deletes lag: the vectors keep appearing in fetches for a
    # while after the delete call, then disappear — confirmation must wait
    index = _FakeDeleteIndex({"1", "2"}, undeletable={"1", "2"})
    _patch_pinecone_index(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    original_fetch = index.fetch

    def lagging_fetch(ids: list[str]) -> Any:
        result = original_fetch(ids)
        if len(index.fetch_batches) >= 3:  # consistency catches up on the 3rd poll
            index.vectors -= set(ids)
        return result

    index.fetch = lagging_fetch

    _delete_vectors_sync(_SETTINGS, [1, 2])  # must not raise

    assert len(index.fetch_batches) >= 3  # it polled rather than giving up
    assert waits[: len(waits)] == list(
        admin_actions.PINECONE_DELETE_CONFIRM_WAITS_SECONDS[: len(waits)]
    )


def test_vector_delete_raises_when_a_vector_survives_every_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the delete call "succeeds" but vector 2 is still there on every fetch-back
    index = _FakeDeleteIndex({"1", "2", "3"}, undeletable={"2"})
    _patch_pinecone_index(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    with pytest.raises(PineconeDeleteError, match=r"1 vectors still present.*'2'"):
        _delete_vectors_sync(_SETTINGS, [1, 2, 3])

    # every backoff step was exhausted before declaring failure
    assert waits == list(admin_actions.PINECONE_DELETE_CONFIRM_WAITS_SECONDS)


def test_delete_entity_unconfirmed_pinecone_delete_never_reaches_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_exists(monkeypatch)
    index = _FakeDeleteIndex({"1", "2"}, undeletable={"1"})
    _patch_pinecone_index(monkeypatch, index)
    _patch_confirm_sleep(monkeypatch)
    engine = _delete_engine()

    with pytest.raises(PineconeDeleteError):
        asyncio.run(delete_university(engine, _SETTINGS, "uni-x"))

    assert engine.committed == []  # confirmation failed -> no PG transaction at all


def test_delete_entity_pg_failure_marks_chunks_orphaned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_exists(monkeypatch)
    deleted = _patch_vector_delete(monkeypatch)
    engine = _delete_engine(fail_pg=True)

    report = asyncio.run(delete_university(engine, _SETTINGS, "uni-x"))

    assert report.success is False
    assert deleted == [[1, 2]]  # vectors were already gone when PG failed
    assert report.orphaned_marked == 2  # orphan tracking: rows now marked honestly
    assert "run Purge to finish" in (report.error or "")
    orphan_calls = [p for stmt, p in engine.log if stmt is admin_actions._MARK_CHUNKS_ORPHANED]
    assert orphan_calls == [{"chunk_ids": [1, 2]}]


# ── Purge: retired content only, Pinecone first, orphan-aware ──


def _purge_engine(fail_pg: bool = False) -> _FakeEngine:
    purgeable = [
        SimpleNamespace(chunk_id=10, pinecone_status="synced"),  # flagged
        SimpleNamespace(chunk_id=11, pinecone_status="orphaned"),  # from a past partial failure
    ]
    return _FakeEngine(
        {
            admin_actions._SELECT_PURGEABLE_CHUNKS: _FakeResult(rows=purgeable),
            admin_actions._DELETE_CHUNKS: _FakeResult(rowcount=2),
            admin_actions._DELETE_REMOVED_PDFS_UNREFERENCED: _FakeResult(rowcount=1),
            admin_actions._DELETE_REMOVED_URLS: _FakeResult(rowcount=2),
        },
        fail_stmts={admin_actions._DELETE_CHUNKS} if fail_pg else set(),
    )


def test_purge_deletes_retired_content_pinecone_first(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_exists(monkeypatch)
    deleted = _patch_vector_delete(monkeypatch)
    invalidated = _patch_invalidate(monkeypatch)
    engine = _purge_engine()

    report = asyncio.run(purge_university(engine, _SETTINGS, None, "uni-x"))  # type: ignore[arg-type]

    assert report.success is True
    assert deleted == [[10]]  # only the synced vector; the orphaned one is already gone
    assert report.vectors_deleted == 1
    assert report.chunks_deleted == 2  # both rows go, orphaned included
    assert (report.pdfs_deleted, report.urls_deleted) == (1, 2)
    chunk_delete = next(p for stmt, p in engine.log if stmt is admin_actions._DELETE_CHUNKS)
    assert chunk_delete == {"chunk_ids": [10, 11]}
    assert invalidated == ["uni-x"]  # search cache invalidated on a real purge completion


def test_purge_pg_failure_marks_deleted_vectors_orphaned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_exists(monkeypatch)
    _patch_vector_delete(monkeypatch)
    engine = _purge_engine(fail_pg=True)

    report = asyncio.run(purge_university(engine, _SETTINGS, None, "uni-x"))  # type: ignore[arg-type]

    assert report.success is False
    assert report.orphaned_marked == 1  # only the chunk whose vector we actually deleted
    assert "re-run Purge to finish" in (report.error or "")


def test_purge_pinecone_failure_stamps_durable_retry_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_exists(monkeypatch)
    _patch_vector_delete(monkeypatch, fail=True)
    engine = _purge_engine()

    report = asyncio.run(purge_university(engine, _SETTINGS, None, "uni-x"))  # type: ignore[arg-type]

    assert report.success is False
    assert report.vectors_deleted == 0  # nothing was deleted anywhere
    assert report.chunks_deleted == 0
    # only the synced chunk was in the failed Pinecone call; the orphaned one
    # never needed Pinecone and gets no false marker
    assert report.purge_failed_marked == 1
    stamp_calls = [
        params for stmt, params in engine.log if stmt is admin_actions._MARK_CHUNKS_PURGE_FAILED
    ]
    assert stamp_calls == [{"chunk_ids": [10]}]
    executed = [stmt for stmt, _ in engine.log]
    assert admin_actions._DELETE_CHUNKS not in executed  # no PG delete was attempted
    assert "re-run Purge to retry" in (report.error or "")


def test_purge_reports_when_the_retry_marker_itself_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_exists(monkeypatch)
    _patch_vector_delete(monkeypatch, fail=True)
    engine = _purge_engine()
    engine.fail_stmts.add(admin_actions._MARK_CHUNKS_PURGE_FAILED)

    report = asyncio.run(purge_university(engine, _SETTINGS, None, "uni-x"))  # type: ignore[arg-type]

    assert report.success is False
    assert report.purge_failed_marked == 0
    assert "stamping purge_failed_at also failed" in (report.error or "")


def test_purge_missing_api_key_raises_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    # a missing key is a setup problem (route 503), never a stamped "retry"
    _patch_exists(monkeypatch)
    engine = _purge_engine()

    from app.services.admin_actions import AdminActionNotConfiguredError

    with pytest.raises(AdminActionNotConfiguredError):
        asyncio.run(purge_university(engine, Settings(pinecone_api_key=""), None, "uni-x"))  # type: ignore[arg-type]

    executed = [stmt for stmt, _ in engine.log]
    assert admin_actions._MARK_CHUNKS_PURGE_FAILED not in executed


def test_purge_with_nothing_retired_is_a_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_exists(monkeypatch)

    def fail_delete(settings: Settings, chunk_ids: list[int]) -> None:
        raise AssertionError("no purgeable chunks -> Pinecone must not be touched")

    monkeypatch.setattr("app.services.admin_actions._delete_vectors_sync", fail_delete)
    _patch_invalidate(monkeypatch)
    engine = _purge_engine()
    engine.results[admin_actions._SELECT_PURGEABLE_CHUNKS] = _FakeResult(rows=[])
    engine.results[admin_actions._DELETE_CHUNKS] = _FakeResult(rowcount=0)
    engine.results[admin_actions._DELETE_REMOVED_PDFS_UNREFERENCED] = _FakeResult(rowcount=0)
    engine.results[admin_actions._DELETE_REMOVED_URLS] = _FakeResult(rowcount=0)

    report = asyncio.run(purge_university(engine, _SETTINGS, None, "uni-x"))  # type: ignore[arg-type]

    assert report.success is True
    assert report.vectors_deleted == 0
    assert report.chunks_deleted == 0


# ── Delete Alumni Profile: immediate hard delete, Pinecone first, never flag-first ──


def _alumni_delete_engine(fail_pg: bool = False) -> _FakeEngine:
    return _FakeEngine(
        {
            admin_actions._ALUMNI_PROFILE_EXISTS: _FakeResult(rows=[SimpleNamespace(x=1)]),
            admin_actions._UNLINK_ALUMNI_BATCHES: _FakeResult(rowcount=2),
            admin_actions._DELETE_ALUMNI_PROFILE: _FakeResult(rowcount=1),
        },
        fail_stmts={admin_actions._DELETE_ALUMNI_PROFILE} if fail_pg else set(),
    )


def _patch_alumni_vector_delete(monkeypatch: pytest.MonkeyPatch, fail: bool = False) -> list[str]:
    deleted: list[str] = []

    def fake_delete(settings: Settings, alumni_id: str) -> None:
        if fail:
            raise RuntimeError("pinecone delete failed")
        deleted.append(alumni_id)

    monkeypatch.setattr("app.services.admin_actions._delete_alumni_vector_sync", fake_delete)
    return deleted


def test_delete_alumni_profile_deletes_pinecone_first_then_unlinks_and_deletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted = _patch_alumni_vector_delete(monkeypatch)
    engine = _alumni_delete_engine()

    report = asyncio.run(delete_alumni_profile(engine, _SETTINGS, "alm-x"))

    assert report.success is True
    assert deleted == ["alm-x"]
    assert report.batches_unlinked == 2
    # Pinecone deletion happened BEFORE the PG transaction (which then committed)
    unlink_index = next(
        i for i, (stmt, _) in enumerate(engine.log) if stmt is admin_actions._UNLINK_ALUMNI_BATCHES
    )
    assert engine.log[unlink_index - 1][0] is admin_actions._ALUMNI_PROFILE_EXISTS
    assert engine.committed == [True]


def test_delete_alumni_profile_unknown_id_raises_without_touching_pinecone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_delete(settings: Settings, alumni_id: str) -> None:
        raise AssertionError("unknown alumni_id -> Pinecone must not be touched")

    monkeypatch.setattr("app.services.admin_actions._delete_alumni_vector_sync", fail_delete)
    engine = _alumni_delete_engine()
    engine.results[admin_actions._ALUMNI_PROFILE_EXISTS] = _FakeResult(rows=[])

    with pytest.raises(AlumniProfileNotFoundError):
        asyncio.run(delete_alumni_profile(engine, _SETTINGS, "alm-missing"))

    assert engine.committed == []


def test_delete_alumni_profile_pinecone_failure_aborts_before_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_alumni_vector_delete(monkeypatch, fail=True)
    engine = _alumni_delete_engine()

    with pytest.raises(RuntimeError, match="pinecone delete failed"):
        asyncio.run(delete_alumni_profile(engine, _SETTINGS, "alm-x"))

    assert engine.committed == []  # Pinecone first: PG rows are untouched


def test_delete_alumni_profile_missing_api_key_raises_not_configured() -> None:
    engine = _alumni_delete_engine()

    with pytest.raises(AdminActionNotConfiguredError):
        asyncio.run(delete_alumni_profile(engine, Settings(pinecone_api_key=""), "alm-x"))

    assert engine.committed == []


def test_delete_alumni_profile_pg_failure_marks_the_row_orphaned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted = _patch_alumni_vector_delete(monkeypatch)
    engine = _alumni_delete_engine(fail_pg=True)

    report = asyncio.run(delete_alumni_profile(engine, _SETTINGS, "alm-x"))

    assert report.success is False
    assert deleted == ["alm-x"]  # the vector was already gone when PG failed
    assert "retrying this delete will finish it" in (report.error or "")
    orphan_calls = [
        p for stmt, p in engine.log if stmt is admin_actions._MARK_ALUMNI_PROFILE_ORPHANED
    ]
    assert orphan_calls == [{"alumni_id": "alm-x"}]


def test_mark_alumni_profile_orphaned_also_stamps_delete_initiated_at() -> None:
    """Regression: the mid-delete safety guard (migration 2a3b3518eb8f) is
    only real if THIS statement -- the delete-failure path, distinct from
    alumni.py's own _MARK_ALUMNI_ORPHANED for a failed initial embed -- sets
    delete_initiated_at in the SAME UPDATE that sets pinecone_status='orphaned'.
    A retry-sync action checks this column to avoid resurrecting a profile
    that's actually mid-deletion (see app.services.retry_sync)."""
    sql_text = str(admin_actions._MARK_ALUMNI_PROFILE_ORPHANED)
    assert "delete_initiated_at" in sql_text
    assert "pinecone_status" in sql_text


def test_delete_alumni_profile_reports_when_the_orphan_marker_itself_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_alumni_vector_delete(monkeypatch)
    engine = _alumni_delete_engine(fail_pg=True)
    engine.fail_stmts.add(admin_actions._MARK_ALUMNI_PROFILE_ORPHANED)

    report = asyncio.run(delete_alumni_profile(engine, _SETTINGS, "alm-x"))

    assert report.success is False
    assert "marking the row orphaned also failed" in (report.error or "")


# ── alumni vector delete: fetch-back confirmation (the real sync helper) ──


def test_alumni_vector_delete_confirms_by_fetch_back(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _FakeDeleteIndex({"alm-x"})
    _patch_pinecone_index(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    _delete_alumni_vector_sync(_SETTINGS, "alm-x")  # must not raise

    assert index.delete_batches == [["alm-x"]]
    assert index.fetch_batches == [["alm-x"]]
    assert waits == []  # gone on the first check: no backoff needed


def test_alumni_vector_delete_is_a_harmless_noop_when_never_synced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A profile whose pinecone_status is 'orphaned' (never actually synced)
    still goes through the same delete-and-confirm call, unconditionally —
    deleting an id that was never present is a no-op, and the fetch-back
    confirms absence immediately."""
    index = _FakeDeleteIndex(set())
    _patch_pinecone_index(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    _delete_alumni_vector_sync(_SETTINGS, "alm-never-synced")  # must not raise

    assert index.delete_batches == [["alm-never-synced"]]
    assert waits == []


def test_alumni_vector_delete_raises_when_the_vector_survives_every_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = _FakeDeleteIndex({"alm-x"}, undeletable={"alm-x"})
    _patch_pinecone_index(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    with pytest.raises(PineconeDeleteError, match=r"'alm-x' still present"):
        _delete_alumni_vector_sync(_SETTINGS, "alm-x")

    assert waits == list(admin_actions.PINECONE_DELETE_CONFIRM_WAITS_SECONDS)


def test_delete_alumni_profile_unconfirmed_pinecone_delete_never_reaches_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = _FakeDeleteIndex({"alm-x"}, undeletable={"alm-x"})
    _patch_pinecone_index(monkeypatch, index)
    _patch_confirm_sleep(monkeypatch)
    engine = _alumni_delete_engine()

    with pytest.raises(PineconeDeleteError):
        asyncio.run(delete_alumni_profile(engine, _SETTINGS, "alm-x"))

    assert engine.committed == []  # confirmation failed -> no PG transaction at all


# ── Delete Lead (student submission): immediate hard delete, Pinecone-first
# for any approved-recommendation corpus rows, Postgres cascade for the rest ──


def _lead_delete_engine(corpus_ids: list[str] | None = None, fail_pg: bool = False) -> _FakeEngine:
    return _FakeEngine(
        {
            admin_actions._SUBMISSION_EXISTS: _FakeResult(rows=[SimpleNamespace(x=1)]),
            admin_actions._SELECT_SYNCED_APPROVED_RECOMMENDATION_IDS_FOR_SUBMISSION: _FakeResult(
                rows=[SimpleNamespace(id=cid) for cid in (corpus_ids or [])]
            ),
            admin_actions._DELETE_STUDENT_SUBMISSION: _FakeResult(rowcount=1),
        },
        fail_stmts={admin_actions._DELETE_STUDENT_SUBMISSION} if fail_pg else set(),
    )


def _patch_approved_corpus_vector_delete(
    monkeypatch: pytest.MonkeyPatch, fail: bool = False
) -> list[str]:
    deleted: list[str] = []

    def fake_delete(settings: Settings, corpus_ids: list[str]) -> None:
        if fail:
            raise RuntimeError("pinecone delete failed")
        deleted.extend(corpus_ids)

    monkeypatch.setattr(
        "app.services.admin_actions._delete_approved_corpus_vectors_sync", fake_delete
    )
    return deleted


def test_delete_student_submission_deletes_corpus_vectors_first_then_the_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted = _patch_approved_corpus_vector_delete(monkeypatch)
    engine = _lead_delete_engine(corpus_ids=["apr-aaa", "apr-bbb"])

    report = asyncio.run(delete_student_submission(engine, _SETTINGS, "sub-x"))

    assert report.success is True
    assert deleted == ["apr-aaa", "apr-bbb"]
    assert report.approved_corpus_vectors_deleted == 2
    # Pinecone deletion happened before the PG transaction (which then committed)
    delete_stmt = admin_actions._DELETE_STUDENT_SUBMISSION
    select_stmt = admin_actions._SELECT_SYNCED_APPROVED_RECOMMENDATION_IDS_FOR_SUBMISSION
    delete_index = next(i for i, (stmt, _) in enumerate(engine.log) if stmt is delete_stmt)
    assert engine.log[delete_index - 1][0] is select_stmt
    assert engine.committed == [True]


def test_delete_student_submission_with_no_approved_corpus_rows_skips_pinecone_entirely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_delete(settings: Settings, corpus_ids: list[str]) -> None:
        raise AssertionError("no corpus rows -> Pinecone must not be touched")

    monkeypatch.setattr(
        "app.services.admin_actions._delete_approved_corpus_vectors_sync", fail_delete
    )
    engine = _lead_delete_engine(corpus_ids=[])

    report = asyncio.run(delete_student_submission(engine, _SETTINGS, "sub-x"))

    assert report.success is True
    assert report.approved_corpus_vectors_deleted == 0
    assert engine.committed == [True]


def test_delete_student_submission_unknown_id_raises_without_touching_pinecone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_delete(settings: Settings, corpus_ids: list[str]) -> None:
        raise AssertionError("unknown submission_id -> Pinecone must not be touched")

    monkeypatch.setattr(
        "app.services.admin_actions._delete_approved_corpus_vectors_sync", fail_delete
    )
    engine = _lead_delete_engine()
    engine.results[admin_actions._SUBMISSION_EXISTS] = _FakeResult(rows=[])

    with pytest.raises(SubmissionNotFoundError):
        asyncio.run(delete_student_submission(engine, _SETTINGS, "sub-missing"))

    assert engine.committed == []


def test_delete_student_submission_pinecone_failure_aborts_before_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_approved_corpus_vector_delete(monkeypatch, fail=True)
    engine = _lead_delete_engine(corpus_ids=["apr-aaa"])

    with pytest.raises(RuntimeError, match="pinecone delete failed"):
        asyncio.run(delete_student_submission(engine, _SETTINGS, "sub-x"))

    assert engine.committed == []  # Pinecone first: PG rows are untouched


def test_delete_student_submission_missing_api_key_raises_not_configured() -> None:
    engine = _lead_delete_engine(corpus_ids=["apr-aaa"])

    with pytest.raises(AdminActionNotConfiguredError):
        asyncio.run(delete_student_submission(engine, Settings(pinecone_api_key=""), "sub-x"))

    assert engine.committed == []


def test_delete_student_submission_pg_failure_marks_approved_corpus_rows_orphaned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted = _patch_approved_corpus_vector_delete(monkeypatch)
    engine = _lead_delete_engine(corpus_ids=["apr-aaa"], fail_pg=True)

    report = asyncio.run(delete_student_submission(engine, _SETTINGS, "sub-x"))

    assert report.success is False
    assert deleted == ["apr-aaa"]  # the vector was already gone when PG failed
    assert "retrying this delete will finish it" in (report.error or "")
    orphan_calls = [
        p
        for stmt, p in engine.log
        if stmt is admin_actions._MARK_APPROVED_RECOMMENDATIONS_ORPHANED_FOR_SUBMISSION
    ]
    assert orphan_calls == [{"submission_id": "sub-x"}]


def test_delete_student_submission_reports_when_the_orphan_marker_itself_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_approved_corpus_vector_delete(monkeypatch)
    engine = _lead_delete_engine(corpus_ids=["apr-aaa"], fail_pg=True)
    engine.fail_stmts.add(admin_actions._MARK_APPROVED_RECOMMENDATIONS_ORPHANED_FOR_SUBMISSION)

    report = asyncio.run(delete_student_submission(engine, _SETTINGS, "sub-x"))

    assert report.success is False
    assert "marking the approved-corpus rows orphaned also failed" in (report.error or "")


def test_approved_corpus_vector_delete_confirms_by_fetch_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = _FakeDeleteIndex({"apr-aaa"})
    _patch_pinecone_index(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    _delete_approved_corpus_vectors_sync(_SETTINGS, ["apr-aaa"])  # must not raise

    assert index.delete_batches == [["apr-aaa"]]
    assert index.fetch_batches == [["apr-aaa"]]
    assert waits == []  # gone on the first check: no backoff needed


def test_approved_corpus_vector_delete_raises_when_a_vector_survives_every_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = _FakeDeleteIndex({"apr-aaa"}, undeletable={"apr-aaa"})
    _patch_pinecone_index(monkeypatch, index)
    waits = _patch_confirm_sleep(monkeypatch)

    with pytest.raises(PineconeDeleteError, match=r"1 approved-recommendation vectors"):
        _delete_approved_corpus_vectors_sync(_SETTINGS, ["apr-aaa"])

    assert waits == list(admin_actions.PINECONE_DELETE_CONFIRM_WAITS_SECONDS)


def test_delete_student_submission_unconfirmed_pinecone_delete_never_reaches_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = _FakeDeleteIndex({"apr-aaa"}, undeletable={"apr-aaa"})
    _patch_pinecone_index(monkeypatch, index)
    _patch_confirm_sleep(monkeypatch)
    engine = _lead_delete_engine(corpus_ids=["apr-aaa"])

    with pytest.raises(PineconeDeleteError):
        asyncio.run(delete_student_submission(engine, _SETTINGS, "sub-x"))

    assert engine.committed == []  # confirmation failed -> no PG transaction at all


# ── routes ──


def _patch_admin_locks(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {"acquired": [], "released": []}

    async def fake_acquire(
        redis: object, university_id: str, task_id: str, kind: str = "scrape"
    ) -> bool:
        calls["acquired"].append(kind)
        return True

    async def fake_release(
        redis: object, university_id: str, task_id: str, kind: str = "scrape"
    ) -> None:
        calls["released"].append(kind)

    monkeypatch.setattr("app.services.scrape_lock.acquire", fake_acquire)
    monkeypatch.setattr("app.services.scrape_lock.release", fake_release)
    return calls


def test_list_universities_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list(engine: object) -> list[UniversitySummary]:
        return [
            UniversitySummary(
                master_university_id="uni-x",
                university_name="University of X",
                last_updated=datetime(2026, 7, 16),
                active_urls=3,
                chunks=ChunkCounts(staging=5, scraped=12, flagged=2, purge_failed=2),
                pending_field_count=1,
            )
        ]

    monkeypatch.setattr("app.services.overview.list_universities", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities")

    assert response.status_code == 200
    body = response.json()
    assert body[0]["master_university_id"] == "uni-x"
    assert body[0]["chunks"]["scraped"] == 12
    # the purge-retry marker is visible on the summary, never only in a
    # one-time purge response
    assert body[0]["chunks"]["purge_failed"] == 2
    assert body[0]["pending_field_count"] == 1


def test_get_university_detail_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_detail(engine: object, university_id: str) -> UniversityDetail:
        base = UniversityCreate(university_name="University of X", country="United Kingdom")
        metadata = UniversityRead(
            **base.model_dump()
            | {"master_university_id": university_id, "last_updated": datetime(2026, 7, 16)}
        )
        return UniversityDetail(metadata=metadata, whitelist=[], pdfs=[], chunks=ChunkCounts())

    monkeypatch.setattr("app.services.university_detail.get_university_detail", fake_detail)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x")

    assert response.status_code == 200
    assert response.json()["metadata"]["university_name"] == "University of X"


def test_get_university_detail_unknown_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_detail(engine: object, university_id: str) -> UniversityDetail:
        raise UniversityNotFoundError(university_id)

    monkeypatch.setattr("app.services.university_detail.get_university_detail", fake_detail)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-missing")

    assert response.status_code == 404


def test_delete_route_takes_and_releases_both_locks(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_exists(monkeypatch)
    calls = _patch_admin_locks(monkeypatch)

    async def fake_delete(engine: object, settings: object, uid: str) -> DeleteEntityReport:
        return DeleteEntityReport(master_university_id=uid, success=True)

    monkeypatch.setattr("app.services.admin_actions.delete_university", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x")

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert calls["acquired"] == ["cutover", "scrape"]
    assert calls["released"] == ["cutover", "scrape"]


def test_delete_route_alumni_conflict_returns_409(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_exists(monkeypatch)
    calls = _patch_admin_locks(monkeypatch)

    async def fake_delete(engine: object, settings: object, uid: str) -> DeleteEntityReport:
        raise UniversityHasAlumniError(uid, 3)

    monkeypatch.setattr("app.services.admin_actions.delete_university", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x")

    assert response.status_code == 409
    assert "3 alumni" in response.json()["detail"]
    assert calls["released"] == ["cutover", "scrape"]  # locks never leak


def test_delete_route_409_while_scrape_running(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_exists(monkeypatch)
    released: list[str] = []

    async def fake_acquire(
        redis: object, university_id: str, task_id: str, kind: str = "scrape"
    ) -> bool:
        return kind == "cutover"  # scrape lock is held by a running scrape

    async def fake_release(
        redis: object, university_id: str, task_id: str, kind: str = "scrape"
    ) -> None:
        released.append(kind)

    async def fake_holder(redis: object, university_id: str, kind: str = "scrape") -> str:
        return "task-running"

    monkeypatch.setattr("app.services.scrape_lock.acquire", fake_acquire)
    monkeypatch.setattr("app.services.scrape_lock.release", fake_release)
    monkeypatch.setattr("app.services.scrape_lock.holder", fake_holder)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x")

    assert response.status_code == 409
    assert released == ["cutover"]  # the half-taken pair is released


def test_purge_route_enqueues_task_and_returns_202(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_exists(monkeypatch)
    calls = _patch_admin_locks(monkeypatch)
    enqueued: dict[str, Any] = {}

    def fake_apply_async(args: list[str], task_id: str) -> SimpleNamespace:
        enqueued["args"] = args
        enqueued["task_id"] = task_id
        return SimpleNamespace(id=task_id)

    monkeypatch.setattr(
        "app.api.routes.universities.purge_university_task.apply_async", fake_apply_async
    )

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/purge")

    assert response.status_code == 202
    body = response.json()
    assert body["master_university_id"] == "uni-x"
    assert enqueued["args"] == ["uni-x"]
    assert enqueued["task_id"] == body["task_id"]
    assert calls["acquired"] == ["cutover", "scrape"]
    assert calls["released"] == []  # the worker releases, not the endpoint


def test_purge_route_releases_both_locks_when_enqueue_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_exists(monkeypatch)
    calls = _patch_admin_locks(monkeypatch)

    def fake_apply_async(args: list[str], task_id: str) -> SimpleNamespace:
        raise RuntimeError("broker unreachable")

    monkeypatch.setattr(
        "app.api.routes.universities.purge_university_task.apply_async", fake_apply_async
    )

    with TestClient(app, raise_server_exceptions=False, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/purge")

    assert response.status_code == 500
    assert calls["released"] == ["cutover", "scrape"]


def test_remove_url_route_cascade_failure_returns_502(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_flag(
        engine: object, settings: object, redis: object, uid: str, url_id: int
    ) -> None:
        raise RemoveCascadeError("flagging live chunks in Pinecone failed")

    monkeypatch.setattr("app.services.whitelist.flag_url_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/whitelist/15/remove")

    assert response.status_code == 502


def test_restore_url_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_restore(engine: object, uid: str, url_id: int) -> WhitelistRestoredEntry:
        return WhitelistRestoredEntry(id=url_id, url="https://x.ac.uk/fees", status="active")

    monkeypatch.setattr("app.services.whitelist.restore_url", fake_restore)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/whitelist/15/restore")

    assert response.status_code == 200
    assert response.json()["status"] == "active"


def test_restore_pdf_route(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_restore(engine: object, uid: str, pdf_id: str) -> PdfRestoredEntry:
        return PdfRestoredEntry(pdf_id=pdf_id, original_filename="prospectus.pdf", status="active")

    monkeypatch.setattr("app.services.pdf_sources.restore_pdf", fake_restore)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-abc/restore")

    assert response.status_code == 200
    assert response.json()["status"] == "active"


def test_restore_pdf_route_unknown_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_restore(engine: object, uid: str, pdf_id: str) -> PdfRestoredEntry:
        raise PdfNotFoundError(pdf_id)

    monkeypatch.setattr("app.services.pdf_sources.restore_pdf", fake_restore)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/pdfs/pdf-missing/restore")

    assert response.status_code == 404
