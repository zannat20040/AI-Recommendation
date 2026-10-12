import asyncio
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.routes import embedding_migration as embedding_migration_route
from app.core.config import Settings
from app.main import app
from app.services import embedding_migration
from tests.conftest import ADMIN_AUTH_HEADERS


class _FakeMappingResult:
    def __init__(self, value: list[dict[str, Any]] | int) -> None:
        self._value = value

    def mappings(self) -> "_FakeMappingResult":
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._value if isinstance(self._value, list) else []

    def scalar(self) -> int | None:
        return self._value if isinstance(self._value, int) else None


class _FakeEngine:
    def __init__(self, results: dict[Any, list[dict[str, Any]] | int]) -> None:
        self._results = results
        self.executed: list[tuple[Any, Any]] = []

    def _conn(self) -> Any:
        engine = self

        class _Conn:
            async def execute(self, stmt: Any, params: Any = None) -> _FakeMappingResult:
                engine.executed.append((stmt, params))
                return _FakeMappingResult(engine._results.get(stmt, []))

        return _Conn()

    @asynccontextmanager
    async def connect(self) -> Any:
        yield self._conn()

    @asynccontextmanager
    async def begin(self) -> Any:
        yield self._conn()


class _FakeEmbedder:
    def __init__(self, *, fail_on: set[int] | None = None, hang_on: set[int] | None = None) -> None:
        self.calls: list[list[str]] = []
        self._fail_on = fail_on or set()
        self._hang_on = hang_on or set()

    async def embed_batch(self, texts: list[str], *, task_type: str) -> list[list[float]]:
        index = len(self.calls)
        self.calls.append(texts)
        if index in self._hang_on:
            await asyncio.sleep(3600)  # never actually reached in a passing test
        if index in self._fail_on:
            raise RuntimeError("gemini embed failed")
        return [[0.1, 0.2] for _ in texts]


def _settings() -> Settings:
    return Settings(pinecone_api_key="pc-test")


def test_run_embedding_migration_processes_all_three_content_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunk_row = {
        "chunk_id": 1,
        "master_university_id": "uni-x",
        "source_type": "url",
        "source_url": "https://x.ac.uk/fees",
        "pdf_id": None,
        "data_type": "tuition_fees",
        "raw_chunked_data": "15,000 GBP",
        "status": "scraped",
        "detected_program_tags": ["MSc Data Science"],
    }
    alumni_row = {"alumni_id": "alm-1", "raw_success_story_text": "A story."}
    approved_row = {
        "id": "apr-1",
        "university_name": "Test University",
        "previous_major": "Computer Science",
        "previous_degree_level": "BSc",
        "desired_degree_level": "masters",
        "desired_course": "Data Science",
        "preferred_countries": ["United Kingdom"],
        "english_test_type": "ielts",
        "english_test_score": 7.5,
        "nationality": "Bangladesh",
        "current_residence_country": "Bangladesh",
    }
    engine = _FakeEngine(
        {
            embedding_migration._SELECT_CHUNKS_INCREMENTAL: [chunk_row],
            embedding_migration._SELECT_ALUMNI_INCREMENTAL: [alumni_row],
            embedding_migration._SELECT_APPROVED_INCREMENTAL: [approved_row],
        }
    )
    embedder = _FakeEmbedder()
    monkeypatch.setattr(embedding_migration, "get_embedder_pool", lambda settings: [embedder])

    chunk_upserts: list[dict[str, Any]] = []
    alumni_upserts: list[tuple[str, list[float]]] = []
    approved_upserts: list[tuple[str, list[float]]] = []
    monkeypatch.setattr(
        embedding_migration,
        "_upsert_chunk_vectors_sync",
        lambda settings, vectors: chunk_upserts.extend(vectors),
    )
    monkeypatch.setattr(
        embedding_migration,
        "_upsert_story_vector_sync",
        lambda settings, alumni_id, values: alumni_upserts.append((alumni_id, values)),
    )
    monkeypatch.setattr(
        embedding_migration,
        "_upsert_corpus_vector_sync",
        lambda settings, corpus_id, values: approved_upserts.append((corpus_id, values)),
    )

    report = asyncio.run(embedding_migration.run_embedding_migration(engine, _settings()))

    assert report.university_chunks_total == 1
    assert report.university_chunks_migrated == 1
    assert report.alumni_total == 1
    assert report.alumni_migrated == 1
    assert report.approved_corpus_total == 1
    assert report.approved_corpus_migrated == 1
    assert report.errors == []

    [chunk_vector] = chunk_upserts
    assert chunk_vector["id"] == "1"
    assert chunk_vector["metadata"]["status"] == "scraped"  # real status, never hardcoded
    assert alumni_upserts == [("alm-1", [0.1, 0.2])]
    assert approved_upserts == [("apr-1", [0.1, 0.2])]
    # the approved-corpus text must reuse _query_text's exact shape, built
    # from the joined student_submissions fields, not the row's own copy
    [approved_texts] = [c for c in embedder.calls if "Data Science" in c[0]]
    assert "Computer Science" in approved_texts[0]
    assert "Test University" in approved_texts[0]

    marked_chunk = [
        p for stmt, p in engine.executed if stmt is embedding_migration._MARK_CHUNK_SYNCED
    ]
    assert marked_chunk == [[{"chunk_id": 1}]]
    marked_alumni = [
        p for stmt, p in engine.executed if stmt is embedding_migration._MARK_ALUMNI_SYNCED
    ]
    assert marked_alumni == [[{"alumni_id": "alm-1"}]]
    marked_approved = [
        p for stmt, p in engine.executed if stmt is embedding_migration._MARK_APPROVED_SYNCED
    ]
    assert marked_approved == [[{"id": "apr-1"}]]


def test_run_embedding_migration_records_batch_errors_without_aborting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing chunk batch must not stop alumni/approved-corpus from
    still being attempted -- each content type's own errors are isolated
    and reported, never silently dropped."""
    engine = _FakeEngine(
        {
            embedding_migration._SELECT_CHUNKS_INCREMENTAL: [
                {
                    "chunk_id": 1,
                    "master_university_id": "uni-x",
                    "source_type": "url",
                    "source_url": "https://x.ac.uk",
                    "pdf_id": None,
                    "data_type": None,
                    "raw_chunked_data": "x",
                    "status": "scraped",
                    "detected_program_tags": [],
                }
            ],
            embedding_migration._SELECT_ALUMNI_INCREMENTAL: [
                {"alumni_id": "alm-1", "raw_success_story_text": "A story."}
            ],
            embedding_migration._SELECT_APPROVED_INCREMENTAL: [],
        }
    )
    embedder = _FakeEmbedder(fail_on={0})  # the chunks batch (called first) fails
    monkeypatch.setattr(embedding_migration, "get_embedder_pool", lambda settings: [embedder])
    monkeypatch.setattr(
        embedding_migration, "_upsert_chunk_vectors_sync", lambda settings, vectors: None
    )
    monkeypatch.setattr(
        embedding_migration,
        "_upsert_story_vector_sync",
        lambda settings, alumni_id, values: None,
    )

    report = asyncio.run(embedding_migration.run_embedding_migration(engine, _settings()))

    assert report.university_chunks_migrated == 0
    assert len(report.errors) == 1
    assert "university_chunks" in report.errors[0]
    # alumni still processed despite the chunks failure above
    assert report.alumni_migrated == 1


def test_run_embedding_migration_round_robins_batches_across_the_whole_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real production incident (2026-10): every batch was going through
    the SAME single key the entire run (sticky rotation only moves off a
    key on a real rate-limit error, which this project's own pacing is
    tuned to avoid triggering), capping throughput at ~1/12th of what 12
    keys should give. get_embedder_pool + round-robin assignment must
    actually spread batches across every embedder in the pool, not just
    the first one."""
    rows = [
        {
            "chunk_id": i,
            "master_university_id": "uni-x",
            "source_type": "url",
            "source_url": "https://x.ac.uk",
            "pdf_id": None,
            "data_type": None,
            "raw_chunked_data": "x",
            "status": "scraped",
            "detected_program_tags": [],
        }
        for i in range(192)  # 6 batches at MIGRATION_EMBED_BATCH_SIZE=32
    ]
    engine = _FakeEngine(
        {
            embedding_migration._SELECT_CHUNKS_INCREMENTAL: rows,
            embedding_migration._SELECT_ALUMNI_INCREMENTAL: [],
            embedding_migration._SELECT_APPROVED_INCREMENTAL: [],
        }
    )
    pool = [_FakeEmbedder(), _FakeEmbedder(), _FakeEmbedder()]
    monkeypatch.setattr(embedding_migration, "get_embedder_pool", lambda settings: pool)
    monkeypatch.setattr(
        embedding_migration, "_upsert_chunk_vectors_sync", lambda settings, vectors: None
    )

    report = asyncio.run(embedding_migration.run_embedding_migration(engine, _settings()))

    assert report.university_chunks_migrated == 192
    # 6 batches across 3 embedders, round-robin -- each must get exactly 2
    assert [len(e.calls) for e in pool] == [2, 2, 2]


def test_run_embedding_migration_treats_a_hung_batch_as_a_failure_not_a_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real production incident (2026-10): progress got stuck on one batch
    indefinitely, with no error and no further movement -- nothing bounded
    the per-batch work as a whole (the embed call was bounded, but the
    Pinecone upsert call had no timeout anywhere). BATCH_DEADLINE_SECONDS
    must convert a hang into a normal, recorded batch failure so the loop
    always keeps moving to the next batch."""
    monkeypatch.setattr(embedding_migration, "BATCH_DEADLINE_SECONDS", 0.05)
    rows = [
        {
            "chunk_id": i,
            "master_university_id": "uni-x",
            "source_type": "url",
            "source_url": "https://x.ac.uk",
            "pdf_id": None,
            "data_type": None,
            "raw_chunked_data": "x",
            "status": "scraped",
            "detected_program_tags": [],
        }
        for i in range(64)  # 2 batches at MIGRATION_EMBED_BATCH_SIZE=32
    ]
    engine = _FakeEngine(
        {
            embedding_migration._SELECT_CHUNKS_INCREMENTAL: rows,
            embedding_migration._SELECT_ALUMNI_INCREMENTAL: [],
            embedding_migration._SELECT_APPROVED_INCREMENTAL: [],
        }
    )
    embedder = _FakeEmbedder(hang_on={0})  # the first batch hangs forever
    monkeypatch.setattr(embedding_migration, "get_embedder_pool", lambda settings: [embedder])
    monkeypatch.setattr(
        embedding_migration, "_upsert_chunk_vectors_sync", lambda settings, vectors: None
    )

    report = asyncio.run(embedding_migration.run_embedding_migration(engine, _settings()))

    assert report.university_chunks_total == 64
    assert report.university_chunks_migrated == 32  # batch 2 still succeeded
    assert len(report.errors) == 1
    assert "university_chunks" in report.errors[0]


def test_run_embedding_migration_default_uses_incremental_select_not_force(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """force defaults to False -- a plain call must query the INCREMENTAL
    statements (which skip already-gemini rows), never the FORCE ones.
    Real product-owner concern: re-running this should not re-burn Gemini
    calls on rows a previous run already finished."""
    engine = _FakeEngine(
        {
            embedding_migration._SELECT_CHUNKS_INCREMENTAL: [],
            embedding_migration._SELECT_ALUMNI_INCREMENTAL: [],
            embedding_migration._SELECT_APPROVED_INCREMENTAL: [],
            # deliberately NOT configured -- if the code queried these by
            # mistake, _FakeEngine's default empty-list fallback would hide
            # the bug, so assert on `executed` directly instead (below).
        }
    )
    monkeypatch.setattr(
        embedding_migration, "get_embedder_pool", lambda settings: [_FakeEmbedder()]
    )

    asyncio.run(embedding_migration.run_embedding_migration(engine, _settings()))

    executed_stmts = {stmt for stmt, _ in engine.executed}
    assert embedding_migration._SELECT_CHUNKS_INCREMENTAL in executed_stmts
    assert embedding_migration._SELECT_ALUMNI_INCREMENTAL in executed_stmts
    assert embedding_migration._SELECT_APPROVED_INCREMENTAL in executed_stmts
    assert embedding_migration._SELECT_CHUNKS_FORCE not in executed_stmts
    assert embedding_migration._SELECT_ALUMNI_FORCE not in executed_stmts
    assert embedding_migration._SELECT_APPROVED_FORCE not in executed_stmts


def test_run_embedding_migration_force_true_uses_force_select(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """force=True is the explicit opt-in to reprocess everything eligible,
    regardless of embedding_model -- must query the FORCE statements."""
    engine = _FakeEngine(
        {
            embedding_migration._SELECT_CHUNKS_FORCE: [],
            embedding_migration._SELECT_ALUMNI_FORCE: [],
            embedding_migration._SELECT_APPROVED_FORCE: [],
        }
    )
    monkeypatch.setattr(
        embedding_migration, "get_embedder_pool", lambda settings: [_FakeEmbedder()]
    )

    asyncio.run(embedding_migration.run_embedding_migration(engine, _settings(), force=True))

    executed_stmts = {stmt for stmt, _ in engine.executed}
    assert embedding_migration._SELECT_CHUNKS_FORCE in executed_stmts
    assert embedding_migration._SELECT_ALUMNI_FORCE in executed_stmts
    assert embedding_migration._SELECT_APPROVED_FORCE in executed_stmts
    assert embedding_migration._SELECT_CHUNKS_INCREMENTAL not in executed_stmts


def test_run_embedding_migration_reports_progress_per_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """on_progress must fire for every content type, including an initial
    (stage, 0, total) call before any batch runs -- the UI's progress bar
    needs a starting point, not just a trickle of post-batch updates."""
    rows = [
        {
            "chunk_id": i,
            "master_university_id": "uni-x",
            "source_type": "url",
            "source_url": "https://x.ac.uk",
            "pdf_id": None,
            "data_type": None,
            "raw_chunked_data": "x",
            "status": "scraped",
            "detected_program_tags": [],
        }
        for i in range(40)  # 2 batches at MIGRATION_EMBED_BATCH_SIZE=32
    ]
    engine = _FakeEngine(
        {
            embedding_migration._SELECT_CHUNKS_INCREMENTAL: rows,
            embedding_migration._SELECT_ALUMNI_INCREMENTAL: [],
            embedding_migration._SELECT_APPROVED_INCREMENTAL: [],
        }
    )
    embedder = _FakeEmbedder()
    monkeypatch.setattr(embedding_migration, "get_embedder_pool", lambda settings: [embedder])
    monkeypatch.setattr(
        embedding_migration, "_upsert_chunk_vectors_sync", lambda settings, vectors: None
    )

    progress_calls: list[tuple[str, int, int, int]] = []
    asyncio.run(
        embedding_migration.run_embedding_migration(
            engine,
            _settings(),
            on_progress=lambda stage, done, total, skipped: progress_calls.append(
                (stage, done, total, skipped)
            ),
        )
    )

    chunk_progress = [c for c in progress_calls if c[0] == "university_chunks"]
    assert chunk_progress == [
        ("university_chunks", 0, 40, 0),
        ("university_chunks", 32, 40, 0),
        ("university_chunks", 40, 40, 0),
    ]
    # the other two stages still report their (empty) start/end too
    assert ("alumni", 0, 0, 0) in progress_calls
    assert ("approved_corpus", 0, 0, 0) in progress_calls


def test_run_embedding_migration_reports_skipped_count_separately_from_processed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real, explicit request (2026-10): an admin couldn't tell from the UI
    whether a smaller-than-expected run was actually skipping already-
    migrated rows or just missing them -- the report/progress must show
    the skip/process split, not just a bare "total" that's already been
    silently filtered by the incremental SELECT."""
    rows = [
        {
            "chunk_id": i,
            "master_university_id": "uni-x",
            "source_type": "url",
            "source_url": "https://x.ac.uk",
            "pdf_id": None,
            "data_type": None,
            "raw_chunked_data": "x",
            "status": "scraped",
            "detected_program_tags": [],
        }
        for i in range(10)
    ]
    engine = _FakeEngine(
        {
            embedding_migration._SELECT_CHUNKS_INCREMENTAL: rows,
            embedding_migration._COUNT_CHUNKS_ELIGIBLE: 30,  # 10 selected, 20 already done
            embedding_migration._SELECT_ALUMNI_INCREMENTAL: [],
            embedding_migration._SELECT_APPROVED_INCREMENTAL: [],
        }
    )
    monkeypatch.setattr(
        embedding_migration, "get_embedder_pool", lambda settings: [_FakeEmbedder()]
    )
    monkeypatch.setattr(
        embedding_migration, "_upsert_chunk_vectors_sync", lambda settings, vectors: None
    )

    report = asyncio.run(embedding_migration.run_embedding_migration(engine, _settings()))

    assert report.university_chunks_total == 10
    assert report.university_chunks_migrated == 10
    assert report.university_chunks_skipped == 20


def test_run_embedding_migration_force_reports_zero_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """force=True never skips anything, so the eligible-count query isn't
    even run -- skipped must always read 0, not a stale/misleading number."""
    engine = _FakeEngine(
        {
            embedding_migration._SELECT_CHUNKS_FORCE: [],
            embedding_migration._SELECT_ALUMNI_FORCE: [],
            embedding_migration._SELECT_APPROVED_FORCE: [],
        }
    )
    monkeypatch.setattr(
        embedding_migration, "get_embedder_pool", lambda settings: [_FakeEmbedder()]
    )

    report = asyncio.run(
        embedding_migration.run_embedding_migration(engine, _settings(), force=True)
    )

    assert report.university_chunks_skipped == 0
    assert report.alumni_skipped == 0
    assert report.approved_corpus_skipped == 0
    executed_stmts = {stmt for stmt, _ in engine.executed}
    assert embedding_migration._COUNT_CHUNKS_ELIGIBLE not in executed_stmts


def test_get_embedding_migration_server_resources_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.server_resources import ServerResources

    monkeypatch.setattr(
        embedding_migration_route,
        "get_server_resources",
        lambda: ServerResources(
            memory_total_gb=16.0, memory_available_gb=8.0, disk_total_gb=100.0, disk_free_gb=50.0
        ),
    )

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/embedding-migration/server-resources")

    assert response.status_code == 200
    assert response.json() == {
        "memory_total_gb": 16.0,
        "memory_available_gb": 8.0,
        "disk_total_gb": 100.0,
        "disk_free_gb": 50.0,
    }


def test_run_embedding_migration_route_returns_202_with_task_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    acquired_with: dict[str, Any] = {}

    async def fake_acquire_lock(redis: object, task_id: str) -> bool:
        acquired_with["task_id"] = task_id
        return True

    enqueued: dict[str, Any] = {}

    def fake_apply_async(args: list[Any], task_id: str) -> Any:
        from types import SimpleNamespace

        enqueued["args"] = args
        enqueued["task_id"] = task_id
        return SimpleNamespace(id=task_id)

    monkeypatch.setattr(embedding_migration_route, "_acquire_running_lock", fake_acquire_lock)
    monkeypatch.setattr(
        embedding_migration_route.run_embedding_migration_task, "apply_async", fake_apply_async
    )

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/embedding-migration/run")

    assert response.status_code == 202
    # the route's own generated task_id must match everywhere -- the lock,
    # the Celery enqueue call, and the HTTP response
    task_id = response.json()["task_id"]
    assert acquired_with["task_id"] == task_id
    assert enqueued["task_id"] == task_id
    # conftest's fixture admin user_id, force defaults to False
    assert enqueued["args"] == ["usr-test-fixture01", False]


def test_run_embedding_migration_route_force_true_passes_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_acquire_lock(redis: object, task_id: str) -> bool:
        return True

    enqueued: dict[str, Any] = {}

    def fake_apply_async(args: list[Any], task_id: str) -> Any:
        from types import SimpleNamespace

        enqueued["args"] = args
        return SimpleNamespace(id=task_id)

    monkeypatch.setattr(embedding_migration_route, "_acquire_running_lock", fake_acquire_lock)
    monkeypatch.setattr(
        embedding_migration_route.run_embedding_migration_task, "apply_async", fake_apply_async
    )

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/embedding-migration/run?force=true")

    assert response.status_code == 202
    assert enqueued["args"] == ["usr-test-fixture01", True]


def test_run_embedding_migration_route_surfaces_real_error_on_enqueue_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real gap found live (2026-10): a plain 500 with no detail reached
    the UI with nothing logged anywhere -- no SSH/Dokploy access meant no
    way to see the real exception. apply_async (or the activity log call
    right after it) failing must now release the lock, log the real
    error, and return a readable detail instead of a bare 500."""

    async def fake_acquire_lock(redis: object, task_id: str) -> bool:
        return True

    def fake_apply_async(args: list[Any], task_id: str) -> Any:
        raise RuntimeError("broker connection refused")

    monkeypatch.setattr(embedding_migration_route, "_acquire_running_lock", fake_acquire_lock)
    monkeypatch.setattr(
        embedding_migration_route.run_embedding_migration_task, "apply_async", fake_apply_async
    )
    deleted_keys: list[str] = []

    class _FakeRedisDeleteOnly:
        async def delete(self, key: str) -> None:
            deleted_keys.append(key)

    logged: dict[str, Any] = {}

    async def fake_log_action(engine: object, user_id: str, action: str, **kw: object) -> None:
        logged["action"] = action
        logged["detail"] = kw.get("detail")

    monkeypatch.setattr(embedding_migration_route.activity_service, "log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        client.app.state.clients.redis = _FakeRedisDeleteOnly()
        response = client.post("/embedding-migration/run")

    assert response.status_code == 500
    assert "broker connection refused" in response.json()["detail"]
    assert logged["action"] == "embedding_migration_failed_to_start"
    assert "broker connection refused" in logged["detail"]
    assert deleted_keys == ["embedding_migration:running"]


def test_run_embedding_migration_route_returns_409_when_already_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_acquire_lock(redis: object, task_id: str) -> bool:
        return False

    monkeypatch.setattr(embedding_migration_route, "_acquire_running_lock", fake_acquire_lock)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/embedding-migration/run")

    assert response.status_code == 409


class _FakeRedisGetDelete:
    def __init__(self, value: bytes | None) -> None:
        self._value = value
        self.deleted_keys: list[str] = []

    async def get(self, key: str) -> bytes | None:
        return self._value

    async def delete(self, key: str) -> None:
        self.deleted_keys.append(key)


def test_cancel_embedding_migration_revokes_task_and_clears_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real incident (2026-10): a wedged run occupied the single
    (--pool=solo) worker for 2+ hours, silently blocking every task
    enqueued after it, with no SSH/Dokploy access to recover. This must
    clear the lock immediately (so a fresh run isn't blocked) and attempt
    a best-effort Celery revoke."""
    revoked: dict[str, Any] = {}
    monkeypatch.setattr(
        embedding_migration_route.celery_app.control,
        "revoke",
        lambda task_id, terminate, signal: revoked.update(
            task_id=task_id, terminate=terminate, signal=signal
        ),
    )
    fake_redis = _FakeRedisGetDelete(b"stuck-task-123")

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        client.app.state.clients.redis = fake_redis
        response = client.post("/embedding-migration/cancel")

    assert response.status_code == 200
    assert response.json() == {"cancelled_task_id": "stuck-task-123"}
    assert revoked == {"task_id": "stuck-task-123", "terminate": True, "signal": "SIGKILL"}
    assert fake_redis.deleted_keys == ["embedding_migration:running"]


def test_cancel_embedding_migration_when_nothing_is_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revoked = {"called": False}
    monkeypatch.setattr(
        embedding_migration_route.celery_app.control,
        "revoke",
        lambda *a, **kw: revoked.update(called=True),
    )
    fake_redis = _FakeRedisGetDelete(None)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        client.app.state.clients.redis = fake_redis
        response = client.post("/embedding-migration/cancel")

    assert response.status_code == 200
    assert response.json() == {"cancelled_task_id": None}
    assert revoked["called"] is False  # nothing to revoke -- never called
    assert fake_redis.deleted_keys == ["embedding_migration:running"]


def test_get_current_embedding_migration_returns_task_id_when_running() -> None:
    """Lets the Maintenance page resume showing progress after a refresh --
    without this, a refresh mid-run silently forgets a task is in flight."""
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        client.app.state.clients.redis = _FakeRedisGet(b"task-xyz789")
        response = client.get("/embedding-migration/current")

    assert response.status_code == 200
    assert response.json() == {"task_id": "task-xyz789"}


def test_get_current_embedding_migration_returns_null_when_idle() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        client.app.state.clients.redis = _FakeRedisGet(None)
        response = client.get("/embedding-migration/current")

    assert response.status_code == 200
    assert response.json() == {"task_id": None}


class _FakeRedisGet:
    def __init__(self, value: bytes | None) -> None:
        self._value = value

    async def get(self, key: str) -> bytes | None:
        return self._value
