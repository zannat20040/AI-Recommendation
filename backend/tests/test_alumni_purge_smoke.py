"""Smoke test: purge_alumni_batch() against REAL Postgres and REAL Pinecone.

Reproduces the exact scenario from the investigation that motivated this
action: store a batch (real alumni_profiles row + real Pinecone vector),
hard-delete the profile (review_status stays 'stored', alumni_id -> NULL --
the terminal state discard_batch() can never reach), then confirm the
pre-existing ghost-data-resurrection behavior (add_documents() re-merging
alumni_staging rows from BEFORE the profile delete) is still real and
unchanged -- this action doesn't fix that path, it adds an alternative way
out that avoids it. Then confirms purge_alumni_batch() removes the batch +
staging rows cleanly, and that it's rejected while a profile is still linked.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head, plus a real
PINECONE_API_KEY.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services import alumni, alumni_intake
from app.services.admin_actions import delete_alumni_profile
from app.services.alumni import (
    BatchStillLinkedError,
    ConfirmedProfile,
    ExtractedAlumniProfile,
    OutcomeRequest,
    purge_alumni_batch,
)
from app.services.alumni_extraction import DocumentExtraction
from app.services.alumni_merge import MergedProfile, empty_field_sources

pytestmark = pytest.mark.smoke


async def _fake_extract_profile(llm: object, redacted_text: str) -> DocumentExtraction:
    if "OLD_DOC_TEXT" in redacted_text:
        return DocumentExtraction(
            document_type="transcript",
            alumni_previous_major="Computer Science",
            alumni_previous_degree_level="BSc",
            alumni_cgpa=3.5,
            alumni_nationality="Bangladesh",
        )
    if "NEW_DOC_TEXT" in redacted_text:
        return DocumentExtraction(document_type="certificate", alumni_cgpa=3.9)
    return DocumentExtraction(document_type="other")


async def _fake_merge_documents(llm: object, documents: list) -> MergedProfile:
    """Records which documents reached the merge instead of running a real
    AI merge -- what's under test is the INPUT SET reaching pass 3, not
    merge quality."""
    _fake_merge_documents.calls.append([(d.upload_id, d.original_filename) for d in documents])  # type: ignore[attr-defined]
    if not documents:
        return MergedProfile(profile=ExtractedAlumniProfile(), field_sources=empty_field_sources())
    last = documents[-1].profile
    return MergedProfile(
        profile=ExtractedAlumniProfile(**last.model_dump(exclude={"document_type"})),
        field_sources=empty_field_sources(),
    )


async def _seed_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Alumni Purge Smoke University')"
            ),
            {"id": university_id},
        )


async def _cleanup(engine: AsyncEngine, university_id: str, batch_id: str | None) -> None:
    async with engine.begin() as conn:
        if batch_id:
            await conn.execute(
                text("DELETE FROM alumni_batches WHERE batch_id = :id"), {"id": batch_id}
            )
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-alumni-purge-smoke-{uuid4().hex[:8]}"
    batch_id: str | None = None
    alumni_id: str | None = None
    _fake_merge_documents.calls = []  # type: ignore[attr-defined]
    try:
        await _seed_university(engine, university_id)

        monkeypatch.setattr(alumni_intake, "extract_profile", _fake_extract_profile)
        monkeypatch.setattr(alumni_intake, "merge_documents", _fake_merge_documents)
        # generate_success_story is gone (2026-08-16, replaced by a real,
        # deterministic, no-LLM template) -- nothing to stub here anymore,
        # map_outcome's real build_alumni_story_text() just runs for real.

        # 1 -- store a real batch (real alumni_profiles row + real Pinecone vector)
        result = await alumni_intake.bulk_upload(
            engine, settings, [("old.txt", b"OLD_DOC_TEXT: a real transcript.")]
        )
        batch_id = result.batch_id
        await alumni.save_review(
            engine,
            batch_id,
            ConfirmedProfile(
                alumni_previous_major="Computer Science",
                alumni_previous_degree_level="BSc",
                alumni_cgpa=3.5,
                alumni_nationality="Bangladesh",
            ),
        )
        stored = await alumni.map_outcome(
            engine,
            settings,
            batch_id,
            OutcomeRequest(
                master_university_id=university_id,
                enrolled_course="MSc Computer Science",
                intake="September 2026",
                degree_level="MSc",
            ),
        )
        alumni_id = stored.alumni_id

        # purge must be rejected while the profile is still linked
        with pytest.raises(BatchStillLinkedError):
            await purge_alumni_batch(engine, batch_id)

        # 2 -- hard-delete the profile: the terminal state (stored, alumni_id NULL)
        await delete_alumni_profile(engine, settings, alumni_id)
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT alumni_id, review_status, stored_at "
                        "FROM alumni_batches WHERE batch_id=:id"
                    ),
                    {"id": batch_id},
                )
            ).one()
        assert row.alumni_id is None
        assert row.review_status == "stored"
        assert row.stored_at is not None

        # 3 -- confirm the pre-existing ghost-resurrection behavior is still
        # real and unchanged: add_documents() re-merges the OLD document too
        _fake_merge_documents.calls.clear()  # type: ignore[attr-defined]
        await alumni_intake.add_documents(
            engine, settings, batch_id, [("new.txt", b"NEW_DOC_TEXT: a real certificate.")]
        )
        merged_filenames = {
            filename
            for call in _fake_merge_documents.calls  # type: ignore[attr-defined]
            for _upload_id, filename in call
        }
        assert merged_filenames == {"old.txt", "new.txt"}  # old.txt genuinely resurfaced

        # add_documents reopened the batch to 'pending_review' -- re-verify the
        # SAME terminal-state precondition purge_alumni_batch checks, this time
        # via a batch that's been through the full reopen path once already
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE alumni_batches SET review_status='stored' WHERE batch_id=:id"),
                {"id": batch_id},
            )

        # 4 -- purge_alumni_batch cleanly removes the batch + cascaded staging rows
        report = await purge_alumni_batch(engine, batch_id)
        assert report.batch_id == batch_id
        assert report.documents_deleted == 2  # old.txt + new.txt

        async with engine.connect() as conn:
            remaining_batch = (
                await conn.execute(
                    text("SELECT 1 FROM alumni_batches WHERE batch_id=:id"), {"id": batch_id}
                )
            ).first()
            remaining_staging = (
                await conn.execute(
                    text("SELECT COUNT(*) FROM alumni_staging WHERE batch_id=:id"), {"id": batch_id}
                )
            ).scalar_one()
        assert remaining_batch is None
        assert remaining_staging == 0
        batch_id = None  # already gone, nothing left for _cleanup to delete
    finally:
        await _cleanup(engine, university_id, batch_id)


def test_purge_alumni_batch_after_profile_delete_real_postgres_and_pinecone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_scenario(monkeypatch))
