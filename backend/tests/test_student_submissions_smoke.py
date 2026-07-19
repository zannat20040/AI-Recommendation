"""Smoke test: the student document-upload pipeline's SQL (joins, cascades,
staleness computation) against real Postgres. Firecrawl/Pinecone are
irrelevant here; the LLM (Pass 2/3) is mocked -- every database write and
every file write is real.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services.alumni_extraction import DocumentExtraction, ExtractedAlumniProfile
from app.services.alumni_merge import MergedProfile
from app.services.student_submissions import (
    SubmitDocumentsMetadata,
    get_submission,
    get_submission_document_bytes,
    list_submissions,
    set_counsellor_verified,
    submit_documents,
)

pytestmark = pytest.mark.smoke

_DOC_A = DocumentExtraction(
    document_type="transcript",
    alumni_previous_major="Computer Science",
    alumni_previous_degree_level="BSc",
    alumni_cgpa=3.7,
    alumni_ielts_score=7.0,
    alumni_work_experience_years=2,
    alumni_publications_count=1,
    alumni_visa_rejection_history=["Australia"],
)


async def _scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)

    async def fake_extract_profile(llm: object, redacted_text: str) -> DocumentExtraction:
        return _DOC_A

    async def fake_merge_documents(llm: object, documents: list[object]) -> MergedProfile:
        return MergedProfile(
            profile=ExtractedAlumniProfile(**_DOC_A.model_dump()), field_sources={}
        )

    import app.services.student_submissions as module

    original_extract = module.extract_profile
    original_merge = module.merge_documents
    module.extract_profile = fake_extract_profile
    module.merge_documents = fake_merge_documents

    submission_id: str | None = None
    try:
        metadata = SubmitDocumentsMetadata(
            name="Jane Doe",
            email="jane@example.com",
            phone="+1 234 567 8900",
            consent_to_contact=True,
            desired_degree_level="masters",
            preferred_countries=["United Kingdom"],
            budget_annual_gbp=20000,
        )
        response = await submit_documents(
            engine, settings, [("transcript.txt", b"some transcript text")], metadata
        )
        submission_id = response.submission_id

        assert response.classification.status == "classified"
        assert response.document_errors == {}

        # ── real Postgres round trip: joins, cascades, recommendations
        # table stays empty (Phase 2 not built) ──
        detail = await get_submission(engine, submission_id)
        assert detail.previous_major == "Computer Science"
        assert detail.cgpa == 3.7
        assert detail.english_test_type == "ielts"
        assert detail.english_test_score == 7.0
        assert detail.visa_rejection_history == ["Australia"]
        assert detail.name == "Jane Doe"
        assert detail.consent_to_contact is True
        assert detail.counsellor_verified is False
        assert detail.recommended_university_ids == []  # Phase 2, deliberately empty
        assert detail.ai_reasoning is None
        assert len(detail.documents) == 1
        assert detail.documents[0].original_filename == "transcript.txt"

        # ── the actual file was really written to disk ──
        data, filename, media_type = await get_submission_document_bytes(
            engine, settings, submission_id, detail.documents[0].document_id
        )
        assert data == b"some transcript text"
        assert filename == "transcript.txt"

        # ── verify + list, including the staleness computation ──
        await set_counsellor_verified(engine, submission_id, True)
        refreshed = await get_submission(engine, submission_id)
        assert refreshed.counsellor_verified is True

        summaries = await list_submissions(engine)
        this_one = next(s for s in summaries if s.submission_id == submission_id)
        assert this_one.stale is False  # verified -- never stale regardless of age

        print("\nALL CHECKS PASSED")
    finally:
        module.extract_profile = original_extract
        module.merge_documents = original_merge
        if submission_id is not None:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM student_submissions WHERE submission_id = :id"),
                    {"id": submission_id},
                )
            storage_dir = Path(settings.pdf_storage_dir) / "student-submissions"
            for child in storage_dir.glob("doc-*"):
                child.unlink(missing_ok=True)
        await engine.dispose()


def test_submit_documents_real_postgres_round_trip() -> None:
    asyncio.run(_scenario())


def test_stale_flag_fires_for_an_old_unverified_submission() -> None:
    async def scenario() -> None:
        settings = get_settings()
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        submission_id = f"sub-{uuid4().hex[:12]}"
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO student_submissions (submission_id, created_at) "
                        "VALUES (:id, NOW() - INTERVAL '61 days')"
                    ),
                    {"id": submission_id},
                )
                await conn.execute(
                    text(
                        "INSERT INTO student_submission_contacts "
                        "(submission_id, name, email, phone) "
                        "VALUES (:id, 'Old Submission', 'old@example.com', '+1 234 567 8900')"
                    ),
                    {"id": submission_id},
                )
            summaries = await list_submissions(engine)
            this_one = next(s for s in summaries if s.submission_id == submission_id)
            assert this_one.stale is True
        finally:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM student_submissions WHERE submission_id = :id"),
                    {"id": submission_id},
                )
            await engine.dispose()

    asyncio.run(scenario())
