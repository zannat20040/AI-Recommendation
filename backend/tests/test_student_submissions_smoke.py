"""Smoke test: the student document-upload pipeline's SQL (joins, cascades,
staleness computation) against real Postgres. Firecrawl/Pinecone are
irrelevant here; the LLM (Pass 2/3) is mocked -- every database write and
every file write is real.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services.alumni_extraction import (
    DocumentExtraction,
    EnglishTestSchema,
    ExtractedAlumniProfile,
)
from app.services.alumni_merge import DocumentRef, FieldSource, MergedProfile
from app.services.llm import LLMOutputError
from app.services.student_submission_admin import (
    AiResponseNotFoundError,
    CandidateNotFoundError,
    DocumentNotFoundError,
    export_leads_csv,
    get_latest_ai_response,
    get_submission,
    get_submission_document_location,
    list_leads,
    list_leads_page,
    list_records,
    list_records_page,
    list_submissions,
    persist_ai_response,
    set_candidate_review_status,
    set_counsellor_verified,
)
from app.services.student_submission_contact import get_contact_email, update_contact_email
from app.services.student_submissions import (
    ReviewSubmissionRequest,
    SubmissionNotFoundError,
    SubmitDocumentsMetadata,
    persist_chat_submission,
    review_submission,
    submit_documents,
)
from app.services.widget import StudentProfilePayload, WorkExperienceSchema

pytestmark = pytest.mark.smoke


_DOC_A = DocumentExtraction(
    document_type="transcript",
    alumni_previous_major="Computer Science",
    alumni_previous_degree_level="BSc",
    alumni_cgpa=3.7,
    alumni_english_test_type="ielts",
    alumni_english_test_score=7.0,
    alumni_work_experience_years=2,
    alumni_publications_count=1,
    alumni_visa_rejection_history=["Australia"],
    alumni_moi_accepted=True,  # a document states this; alumni_english_requirement_waived
    # is deliberately left unset (None) to also exercise the "nothing extracted" path
)


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    """The comprehensive round trip (field_sources, moi_accepted
    persistence, budget/scholarship/preferred_countries, the legacy
    local:// dual-read fallback) -- forced through a MOCKED crm_client.
    upload_file (not a real network call, same technique
    _crm_storage_scenario below uses), not the real CRM allow-list, because
    this scenario's fixture is a .txt file, which that allow-list (PDF/JPG/
    PNG/DOC/DOCX/XLS/XLSX only) would reject -- unrelated to which storage
    backend is in use. file_storage_provider stays at its real "crm"
    default (R2 upload was removed 2026-10-24)."""
    from app.services import file_storage as file_storage_module

    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url)

    file_bytes = b"some transcript text"
    fake_crm_url = f"https://cdn.example/shabujglobal-website/{uuid4().hex}_transcript.txt"

    async def fake_crm_upload_file(client, redis_arg, settings_arg, filename, data, content_type):
        assert data == file_bytes
        return fake_crm_url

    async def fake_get(self: httpx.AsyncClient, url: str, timeout: int) -> httpx.Response:
        assert url == fake_crm_url
        return httpx.Response(200, content=file_bytes, request=httpx.Request("GET", url))

    monkeypatch.setattr(file_storage_module.crm_client, "upload_file", fake_crm_upload_file)
    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    async def fake_extract_profile(llm: object, redacted_text: str) -> DocumentExtraction:
        return _DOC_A

    async def fake_merge_documents(llm: object, documents: list[object]) -> MergedProfile:
        source = FieldSource(
            sources=[
                DocumentRef(upload_id=d.upload_id, original_filename=d.original_filename)
                for d in documents
            ]
        )
        return MergedProfile(
            profile=ExtractedAlumniProfile(**_DOC_A.model_dump()),
            field_sources={
                "alumni_previous_major": source,
                "alumni_previous_degree_level": source,
                "alumni_cgpa": source,
                "alumni_english_test_type": source,
                "alumni_english_test_score": source,
                "alumni_work_experience_years": source,
                "alumni_publications_count": source,
                "alumni_visa_rejection_history": source,
                "alumni_moi_accepted": source,
            },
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
            scholarship_required=False,
        )
        response = await submit_documents(
            engine, settings, redis, [("transcript.txt", file_bytes)], metadata
        )
        submission_id = response.submission_id

        assert response.classification.status == "classified"
        assert response.document_errors == {}
        assert response.extracted_fields.previous_major == "Computer Science"
        assert response.extracted_fields.cgpa == 3.7
        assert response.field_sources["previous_major"].filenames == ["transcript.txt"]
        assert response.field_sources["previous_major"].conflicting is False
        # the previously-dropped signal: extraction found a real MOI
        # acceptance, and it's now surfaced (not just used-then-discarded)
        assert response.extracted_fields.moi_accepted is True
        assert response.extracted_fields.previous_education_fully_english is None
        assert response.field_sources["moi_accepted"].filenames == ["transcript.txt"]
        assert "previous_education_fully_english" not in response.field_sources  # nothing stated it

        # ── real Postgres round trip: joins, cascades, student_submission_
        # recommendations stays empty (§9.15, approved-corpus work deferred) ──
        detail = await get_submission(engine, submission_id)
        assert detail.previous_major == "Computer Science"
        assert detail.cgpa == 3.7
        assert detail.english_test_type == "ielts"
        assert detail.english_test_score == 7.0
        assert detail.visa_rejection_history == ["Australia"]
        assert detail.moi_accepted is True  # persisted from the raw extraction
        assert detail.previous_education_fully_english is None
        assert detail.scholarship_required is False  # manual, from metadata
        assert detail.name == "Jane Doe"
        assert detail.consent_to_contact is True
        assert detail.counsellor_verified is False
        assert detail.recommended_university_ids == []  # §9.15, deliberately empty
        assert detail.ai_reasoning is None
        assert detail.ai_responses == []  # no /matching/search call happened for this submission
        assert len(detail.documents) == 1
        assert detail.documents[0].original_filename == "transcript.txt"

        # ── the actual file was really "uploaded" via the mocked CRM
        # upload call -- download proxies those bytes through this backend
        # rather than redirecting (the CRM gives us no per-object
        # Content-Disposition control, unlike the old R2 redirect path) ──
        document_id = detail.documents[0].document_id
        location = await get_submission_document_location(
            engine, settings, submission_id, document_id
        )
        assert location.redirect_url is None
        assert location.data == file_bytes
        assert location.filename == "transcript.txt"

        # ── legacy dual-read: a pre-CRM-switch local:// row (this codebase's
        # real, documented 2026-07-31 finding: most such rows' physical
        # files were already gone -- 199/212 real rows, DB row survived
        # regardless) must still translate a missing file into the same
        # DocumentNotFoundError a missing row uses, never a raw, unhandled
        # FileNotFoundError that would 500 the real download route.
        # Constructed directly here (submit_documents() itself no longer
        # writes local:// rows at all, post-switch) rather than relying on
        # the real upload path to produce one. ──
        legacy_path = Path(settings.pdf_storage_dir) / "student-submissions" / document_id
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_path.write_bytes(b"legacy local-disk file")
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE student_submission_documents SET storage_path = :p "
                    "WHERE document_id = :d"
                ),
                {"p": f"local://student-submissions/{document_id}", "d": document_id},
            )
        legacy_location = await get_submission_document_location(
            engine, settings, submission_id, document_id
        )
        assert legacy_location.data == b"legacy local-disk file"
        assert legacy_location.redirect_url is None
        legacy_path.unlink()
        with pytest.raises(DocumentNotFoundError):
            await get_submission_document_location(engine, settings, submission_id, document_id)

        # ── review screen finalize: student corrects the cgpa and fills
        # in the preference fields that were always meant to be manual ──
        review_result = await review_submission(
            engine,
            submission_id,
            ReviewSubmissionRequest(
                previous_major="Computer Science",
                previous_degree_level="BSc",
                cgpa=3.9,  # corrected from the raw-extracted 3.7
                cgpa_scale=4.0,
                desired_degree_level="masters",
                english_test=EnglishTestSchema(test_type="ielts", score=7.0),
                # student overrides the extracted signal on the review
                # screen -- proves the FINAL edited value is what's used/
                # persisted, not the raw extraction and not a hardcoded
                # default
                previous_education_fully_english=True,
                moi_accepted=False,
                work_experience=WorkExperienceSchema(years=2, publications_count=1),
                visa_rejection_history=["Australia"],
                budget_annual_gbp=20000,
                preferred_countries=["United Kingdom"],
                intake_preference="fall 2027",
                # student corrects this on the review screen too -- proves
                # the update path threads it, not just the initial insert
                scholarship_required=True,
                priority="high",
            ),
        )
        assert review_result.status == "classified"
        assert "A" in review_result.assigned_categories  # now complete: test+budget+country all set

        reviewed = await get_submission(engine, submission_id)
        assert reviewed.cgpa == 3.9
        assert reviewed.budget_annual_gbp == 20000
        assert reviewed.preferred_countries == ["United Kingdom"]
        assert reviewed.intake_preference == "fall 2027"
        assert reviewed.previous_education_fully_english is True  # student's edited value
        assert reviewed.moi_accepted is False  # overridden from the extracted True
        assert reviewed.scholarship_required is True  # overridden from the initial False
        assert reviewed.priority == "high"  # set for the first time by review_submission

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
        await redis.aclose()


def test_submit_documents_full_field_persistence_real_postgres_round_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_scenario(monkeypatch))


async def _crm_storage_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    """The live default (file_storage_provider="crm") path, real Postgres
    end to end -- real submission/document rows, real get_submission
    (dashboard "documents[]" visibility), real get_submission_document_
    location branching on a real crm:// storage_path. The CRM's own real
    network contract (POST {crm_api_base_url}/upload, field "file", 200
    {"data": {"url": ...}}) was independently confirmed live, once, by
    hand during this session -- not re-verified here on every run, to
    avoid uploading a new throwaway file to the real production CRM
    storage on every smoke-test run. What IS mocked: crm_client.
    upload_file (the one outbound call CrmFileStorage.upload makes) and
    the download-proxy's outbound GET in get_submission_document_location
    -- everything else (DB writes/reads, storage_path construction, the
    crm:// branch selection itself) is real."""
    from app.services import file_storage as file_storage_module

    settings = get_settings()
    assert settings.file_storage_provider == "crm"  # the real live default
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url)

    fake_crm_url = f"https://cdn.example/shabujglobal-website/{uuid4().hex}_transcript.pdf"
    pdf_bytes = b"%PDF-1.4 fake pdf bytes for this one test\n%%EOF"

    async def fake_crm_upload_file(client, redis_arg, settings_arg, filename, data, content_type):
        assert filename.endswith(".pdf")
        assert data == pdf_bytes
        return fake_crm_url

    async def fake_get(self: httpx.AsyncClient, url: str, timeout: int) -> httpx.Response:
        assert url == fake_crm_url
        return httpx.Response(200, content=pdf_bytes, request=httpx.Request("GET", url))

    async def fake_extract_profile(llm: object, redacted_text: str) -> DocumentExtraction:
        return _DOC_A

    async def fake_merge_documents(llm: object, documents: list[object]) -> MergedProfile:
        return MergedProfile(
            profile=ExtractedAlumniProfile(**_DOC_A.model_dump()), field_sources={}
        )

    monkeypatch.setattr(file_storage_module.crm_client, "upload_file", fake_crm_upload_file)
    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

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
            desired_degree_level="masters",
        )
        response = await submit_documents(
            engine, settings, redis, [("transcript.pdf", pdf_bytes)], metadata
        )
        submission_id = response.submission_id

        # ── dashboard visibility: the file shows up on the submission ──
        detail = await get_submission(engine, submission_id)
        assert len(detail.documents) == 1
        assert detail.documents[0].original_filename == "transcript.pdf"
        assert detail.documents[0].document_id
        document_id = detail.documents[0].document_id

        # ── download: real bytes, matching what was "uploaded", proxied
        # (not redirected) and served under the original filename ──
        location = await get_submission_document_location(
            engine, settings, submission_id, document_id
        )
        assert location.redirect_url is None
        assert location.data == pdf_bytes
        assert location.media_type == "application/pdf"
        assert location.filename == "transcript.pdf"
    finally:
        module.extract_profile = original_extract
        module.merge_documents = original_merge
        if submission_id is not None:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM student_submissions WHERE submission_id = :id"),
                    {"id": submission_id},
                )
        await engine.dispose()
        await redis.aclose()


def test_submit_documents_crm_storage_real_postgres_round_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_crm_storage_scenario(monkeypatch))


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


_DOC_QUALITATIVE_ONLY = DocumentExtraction(
    document_type="certificate",
    alumni_previous_major="Electrical Engineering",
    alumni_previous_degree_level="BSc (Honours)",
    alumni_cgpa=None,  # no numeric grade at all
    alumni_grade_descriptor="First Class Honours",
)


def test_submit_documents_with_qualitative_grade_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """A document stating ONLY a qualitative grade (no numeric CGPA) must
    not be blocked as incomplete -- grade_descriptor satisfies the grade
    requirement on its own, end to end through real Postgres."""

    async def scenario() -> None:
        # crm_client.upload_file mocked (not a real network call, same
        # technique _crm_storage_scenario uses) -- unrelated to which
        # storage backend is in use, this scenario's fixture is a .txt
        # file, which the REAL CRM upload API's own allow-list (PDF/JPG/
        # PNG/DOC/DOCX/XLS/XLSX only) would reject.
        from app.services import file_storage as file_storage_module

        settings = get_settings()
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        redis = Redis.from_url(settings.redis_url)

        async def fake_crm_upload_file(
            client, redis_arg, settings_arg, filename, data, content_type
        ):
            return f"https://cdn.example/shabujglobal-website/{uuid4().hex}_certificate.txt"

        monkeypatch.setattr(file_storage_module.crm_client, "upload_file", fake_crm_upload_file)

        async def fake_extract_profile(llm: object, redacted_text: str) -> DocumentExtraction:
            return _DOC_QUALITATIVE_ONLY

        async def fake_merge_documents(llm: object, documents: list[object]) -> MergedProfile:
            source = FieldSource(
                sources=[
                    DocumentRef(upload_id=d.upload_id, original_filename=d.original_filename)
                    for d in documents
                ]
            )
            return MergedProfile(
                profile=ExtractedAlumniProfile(**_DOC_QUALITATIVE_ONLY.model_dump()),
                field_sources={
                    "alumni_previous_major": source,
                    "alumni_previous_degree_level": source,
                    "alumni_grade_descriptor": source,
                },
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
                desired_degree_level="masters",
            )
            response = await submit_documents(
                engine, settings, redis, [("certificate.txt", b"some certificate text")], metadata
            )
            submission_id = response.submission_id

            assert response.classification.status == "classified"  # NOT blocked
            assert response.extracted_fields.cgpa is None
            assert response.extracted_fields.grade_descriptor == "First Class Honours"
            assert response.field_sources["grade_descriptor"].filenames == ["certificate.txt"]

            detail = await get_submission(engine, submission_id)
            assert detail.cgpa is None
            assert detail.grade_descriptor == "First Class Honours"

            # review screen: student edits the grade descriptor, still no
            # numeric cgpa -- must still classify successfully
            review_result = await review_submission(
                engine,
                submission_id,
                ReviewSubmissionRequest(
                    previous_major="Electrical Engineering",
                    previous_degree_level="BSc (Honours)",
                    cgpa=None,
                    grade_descriptor="First Class",
                    desired_degree_level="masters",
                    priority="low",
                ),
            )
            assert review_result.status == "classified"

            reviewed = await get_submission(engine, submission_id)
            assert reviewed.cgpa is None
            assert reviewed.grade_descriptor == "First Class"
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
            await redis.aclose()

    asyncio.run(scenario())


def test_review_submission_raises_not_found_for_unknown_id() -> None:
    async def scenario() -> None:
        settings = get_settings()
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        try:
            with pytest.raises(SubmissionNotFoundError):
                await review_submission(
                    engine,
                    "sub-does-not-exist",
                    ReviewSubmissionRequest(
                        previous_major="X",
                        previous_degree_level="BSc",
                        cgpa=3.0,
                        desired_degree_level="masters",
                        priority="low",
                    ),
                )
        finally:
            await engine.dispose()

    asyncio.run(scenario())


async def _degraded_extraction_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real, confirmed crash (2026-07-31): extract_profile raising
    LLMOutputError ("gemini returned no parsed DocumentExtraction output" --
    a real failure seen in production logs, gemini-3.1-flash-lite is
    documented elsewhere in this codebase as unreliable at structured
    self-report) previously propagated uncaught and 500'd the whole
    request. Must now degrade to a real, usable response: the student still
    reaches the review screen with a clear, honest per-document message,
    never a crash."""
    # crm_client.upload_file mocked (not a real network call, same
    # technique _crm_storage_scenario uses) -- unrelated to which storage
    # backend is in use, this scenario's fixture is a .txt file, which the
    # REAL CRM upload API's own allow-list (PDF/JPG/PNG/DOC/DOCX/XLS/XLSX
    # only) would reject.
    from app.services import file_storage as file_storage_module

    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url)

    async def fake_crm_upload_file(client, redis_arg, settings_arg, filename, data, content_type):
        return f"https://cdn.example/shabujglobal-website/{uuid4().hex}_transcript.txt"

    monkeypatch.setattr(file_storage_module.crm_client, "upload_file", fake_crm_upload_file)

    async def fake_extract_profile_raises(llm: object, redacted_text: str) -> DocumentExtraction:
        raise LLMOutputError("gemini returned no parsed DocumentExtraction output")

    async def fake_merge_documents_empty(llm: object, documents: list[object]) -> MergedProfile:
        # the one document's extraction failed -- nothing real to merge
        assert documents == []
        return MergedProfile(profile=ExtractedAlumniProfile(), field_sources={})

    import app.services.student_submissions as module

    original_extract = module.extract_profile
    original_merge = module.merge_documents
    module.extract_profile = fake_extract_profile_raises
    module.merge_documents = fake_merge_documents_empty

    submission_id: str | None = None
    try:
        metadata = SubmitDocumentsMetadata(
            name="Jane Doe",
            email="jane@example.com",
            phone="+1 234 567 8900",
            desired_degree_level="masters",
        )
        # the real assertion: this must NOT raise (it used to, with a raw
        # LLMOutputError propagating as a 500)
        response = await submit_documents(
            engine, settings, redis, [("transcript.txt", b"some transcript text")], metadata
        )
        submission_id = response.submission_id

        assert response.document_errors == {
            "transcript.txt": (
                "we couldn't automatically read this document -- please review and fill in "
                "the fields below manually"
            )
        }
        # nothing extracted -- an honest, empty-but-valid profile, not a crash
        assert response.extracted_fields.previous_major is None
        assert response.classification.status == "incomplete"

        # the submission itself still persisted for real -- the student's
        # document isn't lost just because extraction failed
        detail = await get_submission(engine, submission_id)
        assert detail.name == "Jane Doe"
        assert len(detail.documents) == 1
        assert detail.documents[0].original_filename == "transcript.txt"
    finally:
        module.extract_profile = original_extract
        module.merge_documents = original_merge
        if submission_id is not None:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM student_submissions WHERE submission_id = :id"),
                    {"id": submission_id},
                )
        await engine.dispose()
        await redis.aclose()


def test_submit_documents_degrades_gracefully_when_extraction_raises_llm_output_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_degraded_extraction_scenario(monkeypatch))


# ── admin lead-visibility Phase 1 (2026-07-31): the chat flow's own
# fire-and-forget persistence, real DB, called directly (not through the
# route/TestClient -- TestClient runs BackgroundTasks synchronously, and a
# real, confirmed finding from building this is that doing so without a
# guard writes real rows into the real dev DB on every non-smoke test run;
# see test_widget.py's _no_real_persistence fixture) ──


async def _persist_chat_submission_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    submission_id = f"sub-smoke-{uuid4().hex[:8]}"
    profile = StudentProfilePayload(
        name="Smoke Test Student",
        email="smoke-test@example.com",
        phone="+44 7911 000222",
        previous_major="Computer Science",
        previous_degree_level="BSc",
        cgpa=3.6,
        cgpa_scale=4.0,
        desired_degree_level="MSc",
        english_test=EnglishTestSchema(test_type="ielts", score=6.5),
        work_experience=WorkExperienceSchema(years=2, publications_count=1),
        nationality="Bangladesh",
        current_residence_country="United Kingdom",
        scholarship_required=True,
        priority="high",
    )
    try:
        # chat flow has no documents table row at all -- confirms this
        # doesn't require one (unlike the upload flow's INSERT_DOCUMENT)
        await persist_chat_submission(engine, submission_id, profile)

        detail = await get_submission(engine, submission_id)
        assert detail.name == "Smoke Test Student"
        assert detail.email == "smoke-test@example.com"
        assert detail.previous_major == "Computer Science"
        assert detail.cgpa == 3.6
        assert detail.english_test_type == "ielts"
        assert detail.english_test_score == 6.5
        assert detail.work_experience_years == 2
        assert detail.publications_count == 1
        assert detail.nationality == "Bangladesh"
        assert detail.scholarship_required is True
        assert detail.priority == "high"
        assert detail.consent_to_contact is False  # no consent checkbox exists in the chat flow
        assert detail.documents == []  # real: chat flow never uploads a document
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM student_submissions WHERE submission_id = :id"),
                {"id": submission_id},
            )
        await engine.dispose()


def test_persist_chat_submission_writes_a_real_row() -> None:
    asyncio.run(_persist_chat_submission_scenario())


async def _persist_ai_response_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    submission_id = f"sub-smoke-{uuid4().hex[:8]}"
    profile = StudentProfilePayload(
        name="Smoke Test Student 2",
        email="smoke-test-2@example.com",
        phone="+44 7911 000333",
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="MSc",
        grade_descriptor="Merit",
        priority="low",
    )
    real_response_json = (
        '{"path": "university_fallback", "opening_message": "Real opening.", '
        '"closing_advice": "Real closing.", "ranked_candidates": '
        '[{"master_university_id": "uni-x", "university_name": "Uni X", '
        '"alumni_id": null, "meets_threshold": false, "rank": 1, '
        '"justification": "Real breakdown."}], '
        '"reasoning_error": null, "message": null, "improvement_advice": null}'
    )
    try:
        await persist_chat_submission(engine, submission_id, profile)
        await persist_ai_response(engine, submission_id, real_response_json)

        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT response_json FROM student_submission_ai_responses "
                        "WHERE submission_id = :id"
                    ),
                    {"id": submission_id},
                )
            ).first()
        assert row is not None
        stored = row.response_json
        assert stored["path"] == "university_fallback"
        assert stored["opening_message"] == "Real opening."
        assert stored["ranked_candidates"][0]["justification"] == "Real breakdown."
        assert stored["ranked_candidates"][0]["meets_threshold"] is False

        # real regression coverage (found live, 2026-10): response_json is
        # JSONB, so asyncpg/SQLAlchemy already hands back a dict, not a
        # JSON string -- get_latest_ai_response must use model_validate,
        # never model_validate_json, or this raises a real
        # pydantic.ValidationError against the live DB.
        result = await get_latest_ai_response(engine, submission_id)
        assert result is not None
        assert result.path == "university_fallback"
        assert result.opening_message == "Real opening."
        assert result.ranked_candidates[0].justification == "Real breakdown."
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM student_submissions WHERE submission_id = :id"),
                {"id": submission_id},
            )
        await engine.dispose()


def test_persist_ai_response_writes_a_real_row() -> None:
    asyncio.run(_persist_ai_response_scenario())


async def _contact_email_scenario() -> None:
    # Email-OTP unlock (Sprint 8/9.x): get_contact_email/update_contact_email
    # against real Postgres -- the resend-otp/contact-email routes' actual
    # DB reads/writes, not just the mocked route-level tests.
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    submission_id = f"sub-smoke-{uuid4().hex[:8]}"
    profile = StudentProfilePayload(
        name="Smoke Test Student 3",
        email="original@example.com",
        phone="+44 7911 000444",
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="MSc",
        grade_descriptor="Merit",
        priority="low",
    )
    try:
        await persist_chat_submission(engine, submission_id, profile)

        assert await get_contact_email(engine, submission_id) == "original@example.com"

        await update_contact_email(engine, submission_id, "updated@example.com")
        assert await get_contact_email(engine, submission_id) == "updated@example.com"

        with pytest.raises(SubmissionNotFoundError):
            await get_contact_email(engine, "sub-does-not-exist-at-all")
        with pytest.raises(SubmissionNotFoundError):
            await update_contact_email(engine, "sub-does-not-exist-at-all", "x@example.com")
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM student_submissions WHERE submission_id = :id"),
                {"id": submission_id},
            )
        await engine.dispose()


def test_contact_email_get_and_update_real_postgres_round_trip() -> None:
    asyncio.run(_contact_email_scenario())


async def _persist_ai_response_never_raises_on_missing_submission_scenario() -> None:
    # real edge case, deliberately not solved with extra synchronization
    # (see Phase 1 report): the widget could theoretically call
    # /matching/search before Stage 1's own background write has actually
    # landed. Confirms this degrades to a logged warning, never an
    # unhandled exception that could surface anywhere.
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    try:
        await persist_ai_response(engine, "sub-does-not-exist-at-all", '{"path": "no_match"}')
    finally:
        await engine.dispose()


def test_persist_ai_response_never_raises_on_missing_submission() -> None:
    asyncio.run(_persist_ai_response_never_raises_on_missing_submission_scenario())


# ── admin record-visibility Phase 2: records list + per-recommendation
# approve/flag, against real Postgres (renamed from /leads 2026-08-01) ──


async def _list_records_and_review_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    submission_id = f"sub-smoke-{uuid4().hex[:8]}"
    profile = StudentProfilePayload(
        name="Smoke Test Record",
        email="smoke-test-record@example.com",
        phone="+44 7911 000444",
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="MSc",
        grade_descriptor="Merit",
        priority="low",
    )
    real_response_json = (
        '{"path": "university_fallback", "opening_message": "Real opening.", '
        '"closing_advice": "Real closing.", "ranked_candidates": '
        '[{"master_university_id": "uni-x", "university_name": "Uni X", '
        '"alumni_id": null, "meets_threshold": false, "rank": 1, '
        '"justification": "Real breakdown."}], '
        '"reasoning_error": null, "message": null, "improvement_advice": null, '
        '"data_quality_note": null}'
    )
    university_id = f"uni-smoke-record-{uuid4().hex[:8]}"
    real_response_json = real_response_json.replace("uni-x", university_id)
    try:
        # a real university_metadata row is required now -- the new
        # ai_response_candidate_reviews table has a real FK on
        # master_university_id (migration fb55dee2bac5), unlike the
        # response_json blob it's derived from.
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata "
                    "(master_university_id, university_name, country) "
                    "VALUES (:id, 'Uni X', 'United Kingdom')"
                ),
                {"id": university_id},
            )
        await persist_chat_submission(engine, submission_id, profile)
        await persist_ai_response(engine, submission_id, real_response_json)

        records = await list_records(engine)
        this_record = next(r for r in records if r.submission_id == submission_id)
        assert this_record.name == "Smoke Test Record"
        assert this_record.email == "smoke-test-record@example.com"
        assert this_record.path == "university_fallback"
        assert (
            this_record.path_label
            == "Based on matching the student's profile against university data"
        )
        assert this_record.opening_message == "Real opening."
        assert this_record.review_status is None
        assert this_record.review_status_label == "Unreviewed"
        assert this_record.improvement_advice is None
        assert this_record.data_quality_note is None
        assert len(this_record.ranked_candidates) == 1
        assert this_record.ranked_candidates[0].university_name == "Uni X"
        assert this_record.ranked_candidates[0].meets_threshold is False
        assert this_record.ranked_candidates[0].confidence_label == "Other option to consider"

        reviewed = await set_candidate_review_status(
            engine, this_record.ai_response_id, university_id, "approved"
        )
        assert reviewed.review_status == "approved"
        assert reviewed.review_status_label == "Approved"
        assert reviewed.master_university_id == university_id

        records_after = await list_records(engine)
        this_record_after = next(r for r in records_after if r.submission_id == submission_id)
        assert this_record_after.review_status == "approved"
        assert this_record_after.review_status_label == "Approved"
        assert this_record_after.ranked_candidates[0].review_status == "approved"
        assert this_record_after.ranked_candidates[0].review_status_label == "Approved"

        with pytest.raises(CandidateNotFoundError):
            await set_candidate_review_status(
                engine, this_record.ai_response_id, "uni-not-a-real-candidate", "approved"
            )
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM student_submissions WHERE submission_id = :id"),
                {"id": submission_id},
            )
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": university_id},
            )
        await engine.dispose()


def test_list_records_and_review_real_postgres_round_trip() -> None:
    asyncio.run(_list_records_and_review_scenario())


# ── Feature 2 (2026-08-01): /admin/leads -- one row per STUDENT, real
# Postgres, covering both a real suggestion and a real "no suggestion" ──


async def _list_leads_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    sub_with_suggestion = f"sub-smoke-{uuid4().hex[:8]}"
    sub_without_suggestion = f"sub-smoke-{uuid4().hex[:8]}"
    profile_with = StudentProfilePayload(
        name="Lead With Suggestion",
        email="lead-with@example.com",
        phone="+44 7911 000666",
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="MSc",
        grade_descriptor="Merit",
        priority="high",
    )
    profile_without = StudentProfilePayload(
        name="Lead Without Suggestion",
        email="lead-without@example.com",
        phone="+44 7911 000777",
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="MSc",
        grade_descriptor="Merit",
        priority="low",
    )
    real_response_json = (
        '{"path": "university_fallback", "opening_message": "Real opening.", '
        '"closing_advice": "Real closing.", "ranked_candidates": '
        '[{"master_university_id": "uni-x", "university_name": "Greenwich", '
        '"alumni_id": null, "meets_threshold": false, "rank": 1, '
        '"justification": "Real breakdown."}, '
        '{"master_university_id": "uni-y", "university_name": "Brunel", '
        '"alumni_id": null, "meets_threshold": false, "rank": 2, '
        '"justification": "Real breakdown."}], '
        '"reasoning_error": null, "message": null, "improvement_advice": null, '
        '"data_quality_note": null}'
    )
    try:
        await persist_chat_submission(engine, sub_with_suggestion, profile_with)
        await persist_ai_response(engine, sub_with_suggestion, real_response_json)
        # deliberately NO ai_response for this one -- a real lead that
        # hasn't had a matching search stored yet
        await persist_chat_submission(engine, sub_without_suggestion, profile_without)

        leads = await list_leads(engine)
        lead_with = next(lead for lead in leads if lead.submission_id == sub_with_suggestion)
        lead_without = next(lead for lead in leads if lead.submission_id == sub_without_suggestion)

        assert lead_with.name == "Lead With Suggestion"
        assert lead_with.priority == "high"
        assert lead_with.priority_label == "High"
        assert lead_with.review_status is None
        assert lead_with.review_status_label == "Unreviewed"
        assert lead_with.suggested_universities == ["Greenwich", "Brunel"]

        assert lead_without.priority == "low"
        assert lead_without.priority_label == "Low"
        assert lead_without.suggested_universities == []
    finally:
        async with engine.begin() as conn:
            for sub_id in (sub_with_suggestion, sub_without_suggestion):
                await conn.execute(
                    text("DELETE FROM student_submissions WHERE submission_id = :id"),
                    {"id": sub_id},
                )
        await engine.dispose()


def test_list_leads_real_postgres_round_trip() -> None:
    asyncio.run(_list_leads_scenario())


async def _list_leads_page_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    token = f"pgtoken{uuid4().hex[:10]}"  # isolates this test's rows from any real leads
    sub_ids = [f"sub-smoke-{uuid4().hex[:8]}" for _ in range(5)]
    priorities = ["low", "high", "low", "high", "low"]  # inserted oldest -> newest
    try:
        for i, (sub_id, priority) in enumerate(zip(sub_ids, priorities, strict=True)):
            await persist_chat_submission(
                engine,
                sub_id,
                StudentProfilePayload(
                    name=f"Page Lead {i} {token}",
                    email=f"page-{i}@example.com",
                    phone="+44 7911 000999",
                    previous_major="Computer Science",
                    previous_degree_level="BSc",
                    desired_degree_level="MSc",
                    grade_descriptor="Merit",
                    priority=priority,  # type: ignore[arg-type]
                ),
            )

        async def page(n: int, **kw: Any) -> Any:
            args: dict[str, Any] = {
                "page": n,
                "page_size": 2,
                "tab": "all",
                "priority": "all",
                "sort": "created_at",
                "date_from": None,
                "date_to": None,
                "search": token,
            }
            args.update(kw)
            return await list_leads_page(engine, **args)

        p1, p2, p3 = await page(1), await page(2), await page(3)
        # newest first, 2 per page, 5 rows -> 2 + 2 + 1, no repeats or gaps
        assert [len(p.items) for p in (p1, p2, p3)] == [2, 2, 1]
        assert p1.total == 5 and p1.total_pages == 3
        got = [lead.submission_id for p in (p1, p2, p3) for lead in p.items]
        assert got == list(reversed(sub_ids))

        # counts + stats are computed server-side
        assert p1.tab_counts.all == 5 and p1.tab_counts.unreviewed == 5
        assert p1.tab_counts.approved == 0 and p1.tab_counts.flagged == 0
        assert p1.stats.total >= 5 and p1.stats.high_priority >= 2  # whole table, unfiltered

        # a page past the end is clamped to the last real page
        beyond = await page(99)
        assert beyond.page == 3 and [x.submission_id for x in beyond.items] == [sub_ids[0]]

        # priority filter changes the total and the pages
        high = await page(1, priority="high")
        assert high.total == 2 and {x.submission_id for x in high.items} == {sub_ids[1], sub_ids[3]}
        assert high.tab_counts.all == 2  # tab counts follow the non-tab filters
        low = await page(1, priority="low", page_size=10)
        assert low.total == 3

        # priority sort: both "high" first, newest first inside each tier
        by_priority = await page(1, sort="priority", page_size=10)
        assert [x.submission_id for x in by_priority.items] == [
            sub_ids[3],
            sub_ids[1],
            sub_ids[4],
            sub_ids[2],
            sub_ids[0],
        ]

        # tab filter + empty results
        assert (await page(1, tab="approved")).total == 0
        assert (await page(1, tab="approved")).items == []
        assert (await page(1, search="no-such-person-" + token)).total == 0
        # date filter: far-future start excludes everything
        assert (await page(1, date_from="2999-01-01")).total == 0
    finally:
        async with engine.begin() as conn:
            for sub_id in sub_ids:
                await conn.execute(
                    text("DELETE FROM student_submissions WHERE submission_id = :id"),
                    {"id": sub_id},
                )
        await engine.dispose()


def test_list_leads_page_real_postgres_round_trip() -> None:
    asyncio.run(_list_leads_page_scenario())


async def _list_records_page_scenario() -> None:
    import json

    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    token = f"recpg{uuid4().hex[:10]}"  # isolates this test's rows from real records
    uni_a, uni_b = f"uni-smoke-recpg-{uuid4().hex[:8]}", f"uni-smoke-recpg-{uuid4().hex[:8]}"
    sub_ids = [f"sub-smoke-{uuid4().hex[:8]}" for _ in range(4)]

    def response_json() -> str:
        candidates = [
            {
                "master_university_id": uid,
                "university_name": name,
                "alumni_id": None,
                "meets_threshold": False,
                "rank": rank,
                "justification": "Real breakdown.",
            }
            for rank, (uid, name) in enumerate([(uni_a, "Uni A"), (uni_b, "Uni B")], start=1)
        ]
        return json.dumps(
            {"path": "university_fallback", "opening_message": "Hi.", "closing_advice": "Bye.",
             "ranked_candidates": candidates, "reasoning_error": None, "message": None,
             "improvement_advice": None, "data_quality_note": None}
        )  # fmt: skip

    async def page(**kw: Any) -> Any:
        args: dict[str, Any] = {"page": 1, "page_size": 10, "tab": "all", "search": token}
        args.update(kw)
        return await list_records_page(engine, **args)

    try:
        async with engine.begin() as conn:
            for uid in (uni_a, uni_b):
                await conn.execute(
                    text(
                        "INSERT INTO university_metadata (master_university_id, university_name, "
                        "country) VALUES (:id, 'Smoke Uni', 'United Kingdom')"
                    ),
                    {"id": uid},
                )
        before = (await page(search=None)).tab_counts
        for i, sub_id in enumerate(sub_ids):
            await persist_chat_submission(
                engine,
                sub_id,
                StudentProfilePayload(
                    name=f"Rec {i} {token}",
                    email=f"rec-{i}@example.com",
                    phone="+44 7911 000555",
                    previous_major="Computer Science",
                    previous_degree_level="BSc",
                    desired_degree_level="MSc",
                    grade_descriptor="Merit",
                    priority="low",
                ),
            )
            await persist_ai_response(engine, sub_id, response_json())
        ids = {r.name: r.ai_response_id for r in (await page()).items}
        by_i = [ids[f"Rec {i} {token}"] for i in range(4)]
        # r0: nothing reviewed | r1: HALF approved (A only) | r2: both approved | r3: A flagged
        await set_candidate_review_status(engine, by_i[1], uni_a, "approved")
        await set_candidate_review_status(engine, by_i[2], uni_a, "approved")
        await set_candidate_review_status(engine, by_i[2], uni_b, "approved")
        await set_candidate_review_status(engine, by_i[3], uni_a, "flagged")

        everything = await page()
        assert everything.total == 4
        status = {r.ai_response_id: r.review_status for r in everything.items}
        # a half-approved record must NOT read as approved
        assert status == {by_i[0]: None, by_i[1]: None, by_i[2]: "approved", by_i[3]: "flagged"}

        # tab filters + the search narrowing together
        assert {r.ai_response_id for r in (await page(tab="approved")).items} == {by_i[2]}
        assert {r.ai_response_id for r in (await page(tab="flagged")).items} == {by_i[3]}
        assert {r.ai_response_id for r in (await page(tab="unreviewed")).items} == {
            by_i[0],
            by_i[1],
        }
        # search also matches the status label, like the old in-browser search
        flagged_hits = {
            r.ai_response_id for r in (await page(search="flagged", page_size=100)).items
        }
        approved_hits = {
            r.ai_response_id for r in (await page(search="Approved", page_size=100)).items
        }
        assert by_i[3] in flagged_hits and by_i[2] not in flagged_hits
        assert by_i[2] in approved_hits and by_i[1] not in approved_hits  # half-approved isn't
        assert (await page(search="no-such-student-" + token)).total == 0
        # LIKE wildcards in the user's text are literal
        assert (await page(search="%")).total == 0
        assert (await page(search="_")).total == 0

        # 2 per page, newest first, no repeats; a page past the end is clamped
        p1, p2 = await page(page_size=2), await page(page=2, page_size=2)
        assert [len(p1.items), len(p2.items)] == [2, 2] and p1.total_pages == 2
        assert [r.ai_response_id for r in p1.items + p2.items] == list(reversed(by_i))
        assert (await page(page=99, page_size=2)).page == 2

        # tab counts: "all" counts records, the rest count candidates, whole table
        after = (await page(search=None)).tab_counts
        assert after.all - before.all == 4
        assert after.unreviewed - before.unreviewed == 4  # r0: 2, r1: 1 (B), r3: 1 (B)
        assert after.approved - before.approved == 3  # r1: 1, r2: 2
        assert after.flagged - before.flagged == 1  # r3: A
    finally:
        async with engine.begin() as conn:
            for sub_id in sub_ids:
                await conn.execute(
                    text("DELETE FROM student_submissions WHERE submission_id = :id"),
                    {"id": sub_id},
                )
            for uid in (uni_a, uni_b):
                await conn.execute(
                    text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                    {"id": uid},
                )
        await engine.dispose()


def test_list_records_page_real_postgres_round_trip() -> None:
    asyncio.run(_list_records_page_scenario())


# ── admin leads CSV export -- real Postgres, real filter predicates,
# real ranked_candidates/document json_agg ──


async def _export_leads_csv_scenario() -> None:
    import csv
    import io

    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    sub_high = f"sub-smoke-{uuid4().hex[:8]}"
    sub_low = f"sub-smoke-{uuid4().hex[:8]}"
    profile_high = StudentProfilePayload(
        name="Export High Priority",
        email="export-high@example.com",
        phone="+44 7911 000888",
        previous_major="Computer Science",
        previous_degree_level="BSc",
        cgpa=3.6,
        cgpa_scale=4.0,
        desired_degree_level="MSc",
        priority="high",
    )
    profile_low = StudentProfilePayload(
        name="Export Low Priority",
        email="export-low@example.com",
        phone="+44 7911 000999",
        previous_major="Physics",
        previous_degree_level="BSc",
        desired_degree_level="MSc",
        priority="low",
    )
    real_response_json = (
        '{"path": "university_fallback", "opening_message": "Real opening.", '
        '"closing_advice": "Real closing.", "ranked_candidates": '
        '[{"master_university_id": "uni-x", "university_name": "Greenwich", '
        '"alumni_id": null, "meets_threshold": true, "rank": 1, '
        '"justification": "A real, specific justification."}], '
        '"reasoning_error": null, "message": null, "improvement_advice": null, '
        '"data_quality_note": null}'
    )
    try:
        await persist_chat_submission(engine, sub_high, profile_high)
        await persist_ai_response(engine, sub_high, real_response_json)
        await persist_chat_submission(engine, sub_low, profile_low)

        # Unfiltered: both real rows present, "NA" for every genuinely
        # missing field, real values for what was actually provided.
        csv_text = await export_leads_csv(
            engine, settings, tab="all", priority="all", date_from=None, date_to=None, search=None
        )
        reader = csv.DictReader(io.StringIO(csv_text))
        by_email = {row["Email"]: row for row in reader}
        assert "export-high@example.com" in by_email
        assert "export-low@example.com" in by_email

        row_high = by_email["export-high@example.com"]
        assert row_high["Name"] == "Export High Priority"
        assert row_high["Priority"] == "High"
        assert row_high["CGPA"] == "3.6"
        assert row_high["Grade Descriptor"] == "NA"  # genuinely never provided
        assert row_high["Recommended Universities"] == (
            "Greenwich (Based on matching the student's profile against "
            "university data, Strong Match, Unreviewed)"
        )
        assert (
            row_high["Recommendation Justifications"]
            == "Greenwich: A real, specific justification."
        )
        assert row_high["Document Links"] == "NA"  # no documents attached
        assert "Document Filenames" not in row_high
        assert "Document Types" not in row_high

        row_low = by_email["export-low@example.com"]
        assert row_low["Priority"] == "Low"
        assert row_low["Recommended Universities"] == "NA"  # no AI response stored at all

        # priority=high filter: only the real high-priority row comes back.
        csv_high_only = await export_leads_csv(
            engine, settings, tab="all", priority="high", date_from=None, date_to=None, search=None
        )
        emails_high_only = {row["Email"] for row in csv.DictReader(io.StringIO(csv_high_only))}
        assert "export-high@example.com" in emails_high_only
        assert "export-low@example.com" not in emails_high_only

        # search filter: matches only the row it should.
        csv_searched = await export_leads_csv(
            engine,
            settings,
            tab="all",
            priority="all",
            date_from=None,
            date_to=None,
            search="export-low",
        )
        emails_searched = {row["Email"] for row in csv.DictReader(io.StringIO(csv_searched))}
        assert emails_searched == {"export-low@example.com"}
    finally:
        async with engine.begin() as conn:
            for sub_id in (sub_high, sub_low):
                await conn.execute(
                    text("DELETE FROM student_submissions WHERE submission_id = :id"),
                    {"id": sub_id},
                )
        await engine.dispose()


def test_export_leads_csv_real_postgres_round_trip() -> None:
    asyncio.run(_export_leads_csv_scenario())


async def _set_candidate_review_status_raises_for_unknown_id_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    try:
        with pytest.raises(AiResponseNotFoundError):
            await set_candidate_review_status(engine, 999_999_999, "uni-x", "approved")
    finally:
        await engine.dispose()


def test_set_candidate_review_status_raises_for_unknown_id() -> None:
    asyncio.run(_set_candidate_review_status_raises_for_unknown_id_scenario())


# ── Phase 4 (CRM API): get_submission()'s new ai_responses field ──


async def _get_submission_includes_ai_responses_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    submission_id = f"sub-smoke-{uuid4().hex[:8]}"
    profile = StudentProfilePayload(
        name="Smoke Test CRM Lead",
        email="smoke-test-crm-lead@example.com",
        phone="+44 7911 000555",
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="MSc",
        grade_descriptor="Merit",
        priority="low",
    )
    real_response_json = (
        '{"path": "no_match", "opening_message": "Real opening.", '
        '"closing_advice": "Real closing.", "ranked_candidates": [], '
        '"reasoning_error": null, "message": null, '
        '"improvement_advice": "Real, honest near-miss advice."}'
    )
    try:
        await persist_chat_submission(engine, submission_id, profile)
        await persist_ai_response(engine, submission_id, real_response_json)

        detail = await get_submission(engine, submission_id)
        assert len(detail.ai_responses) == 1
        response = detail.ai_responses[0]
        assert response.path == "no_match"
        assert response.opening_message == "Real opening."
        assert response.closing_advice == "Real closing."
        assert response.improvement_advice == "Real, honest near-miss advice."
        assert response.review_status is None
        assert response.ranked_candidates == []

        # a second real call (the widget's own "Try again" retry) adds a
        # second row, oldest first -- never overwritten
        await persist_ai_response(
            engine,
            submission_id,
            '{"path": "university_fallback", "opening_message": "Second try.", '
            '"closing_advice": null, "ranked_candidates": [], '
            '"reasoning_error": null, "message": null, "improvement_advice": null}',
        )
        detail_after_retry = await get_submission(engine, submission_id)
        assert len(detail_after_retry.ai_responses) == 2
        assert detail_after_retry.ai_responses[0].opening_message == "Real opening."
        assert detail_after_retry.ai_responses[1].opening_message == "Second try."
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM student_submissions WHERE submission_id = :id"),
                {"id": submission_id},
            )
        await engine.dispose()


def test_get_submission_includes_ai_responses() -> None:
    asyncio.run(_get_submission_includes_ai_responses_scenario())
