"""Smoke test: the real background-processing path for /alumni/bulk-upload-zip
(app.worker.process_alumni_zip_upload), against REAL Postgres and REAL Redis.

Moved off the request/response cycle 2026-10 (see docs/roadmap.md §9 -- a
proxy timeout in front of this backend could cut the connection before a
many-document zip's real OCR/redaction/LLM processing time finished, even
though the backend kept working and the batch was created successfully
regardless). This test proves the real end-to-end handoff: the route's
temp-file staging (app.services.alumni_intake.stage_temp_zip), the Celery
task body reading it back, deleting it, running the exact same
bulk_upload_zip() pipeline, and reporting through the exact same
upload-status Redis record (app.services.upload_status) the frontend polls
-- not a mock of any of those pieces.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres redis and migrations at head.
"""

import asyncio
import io
import zipfile
from pathlib import Path
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import alumni_intake, upload_status
from app.services.alumni import ExtractedAlumniProfile
from app.services.alumni_extraction import DocumentExtraction
from app.services.alumni_merge import MergedProfile, empty_field_sources
from app.worker import _run_alumni_zip_upload_with_fresh_engine

pytestmark = pytest.mark.smoke


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


async def _fake_extract_profile(llm: object, redacted_text: str) -> DocumentExtraction:
    return DocumentExtraction(document_type="certificate", alumni_cgpa=3.8)


async def _fake_merge_documents(llm: object, documents: list) -> MergedProfile:
    return MergedProfile(
        profile=ExtractedAlumniProfile(alumni_cgpa=3.8), field_sources=empty_field_sources()
    )


async def _cleanup(batch_id: str | None, attempt_id: str) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url)
    try:
        if batch_id:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM alumni_batches WHERE batch_id = :id"), {"id": batch_id}
                )
        await redis.delete(f"alumni_upload:{attempt_id}")
    finally:
        await redis.aclose()
        await engine.dispose()


async def _success_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(alumni_intake, "extract_profile", _fake_extract_profile)
    monkeypatch.setattr(alumni_intake, "merge_documents", _fake_merge_documents)

    settings = get_settings()
    attempt_id = f"attempt-zip-smoke-{uuid4().hex[:8]}"
    zip_bytes = _make_zip({"certificate.txt": b"A clean, real student record."})

    redis = Redis.from_url(settings.redis_url)
    batch_id: str | None = None
    try:
        await upload_status.set_processing(redis, attempt_id)
        temp_path = await alumni_intake.stage_temp_zip(settings, zip_bytes)
        assert Path(temp_path).is_file()  # really written to the shared volume path

        result = await _run_alumni_zip_upload_with_fresh_engine(
            attempt_id, temp_path, "real-smoke-test.zip"
        )
        batch_id = result["batch_id"]

        # the temp file is gone -- it never outlives the one task run that
        # reads it (real PII, same reasoning as every other "raw content is
        # never persisted" rule in this pipeline)
        assert not Path(temp_path).exists()

        status = await upload_status.get_status(redis, attempt_id)
        assert status == {"status": "done", "batch_id": batch_id}

        async with create_async_engine(settings.database_url, pool_pre_ping=True).connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT batch_id FROM alumni_batches WHERE batch_id = :id"),
                    {"id": batch_id},
                )
            ).first()
            assert row is not None  # the real batch genuinely landed in Postgres
            doc_count = (
                await conn.execute(
                    text("SELECT COUNT(*) FROM alumni_staging WHERE batch_id = :id"),
                    {"id": batch_id},
                )
            ).scalar_one()
            assert doc_count == 1
    finally:
        await redis.aclose()
        await _cleanup(batch_id, attempt_id)


def test_zip_upload_worker_real_postgres_and_redis_round_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_success_scenario(monkeypatch))


async def _failure_scenario() -> None:
    """A zip that fails validation (over the file-count limit) must still
    report through upload-status as failed AND still clean up its temp
    file -- the failure path's cleanup is the one most at risk of being
    skipped by an unguarded early return/exception."""
    settings = get_settings()
    attempt_id = f"attempt-zip-smoke-fail-{uuid4().hex[:8]}"
    zip_bytes = _make_zip({f"doc{i}.txt": b"x" for i in range(alumni_intake.MAX_FILES_PER_ZIP + 1)})

    redis = Redis.from_url(settings.redis_url)
    try:
        await upload_status.set_processing(redis, attempt_id)
        temp_path = await alumni_intake.stage_temp_zip(settings, zip_bytes)

        with pytest.raises(alumni_intake.TooManyZipEntriesError):
            await _run_alumni_zip_upload_with_fresh_engine(
                attempt_id, temp_path, "too-many-files.zip"
            )

        assert not Path(temp_path).exists()  # cleaned up even on the failure path

        status = await upload_status.get_status(redis, attempt_id)
        assert status is not None
        assert status["status"] == "failed"
        assert str(alumni_intake.MAX_FILES_PER_ZIP) in status["error"]  # names the real limit
    finally:
        await redis.aclose()
        await _cleanup(None, attempt_id)


def test_zip_upload_worker_cleans_up_temp_file_and_reports_failure() -> None:
    asyncio.run(_failure_scenario())
