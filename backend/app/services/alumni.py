"""Alumni pipeline: bulk upload -> review -> outcome -> storage split.

Flow (roadmap Sprint 5):
1. bulk_upload: per file — extract text, PASS 1 deterministic PII strip (in
   memory; the raw file/text is never persisted), PASS 2 LLM structured
   extraction over the REDACTED text, stage everything for review.
2. review: staff corrects the pre-filled profile in the Review Modal; text
   fields are scanned for PII and refused on a hit.
3. outcome: staff maps the accepted university/course/intake. This finalizes:
   the success story is AI-written from the CONFIRMED, ANONYMIZED profile —
   never from the documents — then the storage split runs: the full row goes
   to Postgres alumni_profiles; ONLY alumni_id + the story embedding go to
   the Pinecone alumni index (CLAUDE.md: no GPA/IELTS/budget in vector
   metadata, ever). A failed upsert marks the row pinecone_status='orphaned'.
"""

import asyncio
import json
from datetime import datetime
from typing import Any
from uuid import uuid4

from pinecone import Pinecone
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import universities
from app.services.alumni_extraction import (
    ExtractedAlumniProfile,
    extract_document_text,
    extract_profile,
)
from app.services.llm import LLMRateLimitError, StructuredLLM, get_structured_llm
from app.services.pii import redact_pii, scan_pii

MAX_DOCUMENT_BYTES = 15 * 1024 * 1024


class UploadNotFoundError(Exception):
    def __init__(self, upload_id: str) -> None:
        super().__init__(f"alumni upload {upload_id!r} does not exist")


class NotReviewedError(Exception):
    def __init__(self, upload_id: str) -> None:
        super().__init__(
            f"alumni upload {upload_id!r} has no confirmed profile yet — review it first"
        )


class AlreadyStoredError(Exception):
    def __init__(self, upload_id: str, alumni_id: str) -> None:
        super().__init__(f"alumni upload {upload_id!r} is already stored as {alumni_id!r}")


class PiiInInputError(Exception):
    def __init__(self, where: str, findings: list[str]) -> None:
        super().__init__(
            f"{where} contains PII-looking content ({len(findings)} finding(s), "
            f"e.g. {findings[:3]}) — remove it before storing"
        )


class StoryGenerationError(Exception):
    """The success-story LLM call failed after retries; retry the outcome call."""


class ConfirmedProfile(ExtractedAlumniProfile):
    """The Review Modal's output — same fields, but the NOT NULL columns are required."""

    alumni_previous_major: str = Field(min_length=1, max_length=255)
    alumni_cgpa: float
    alumni_tuition_budget_paid: int
    alumni_work_experience_years: int = 0
    alumni_publications_count: int = 0
    alumni_study_gap_years: int = 0
    alumni_moi_accepted: bool = False
    alumni_got_scholarship: bool = False
    alumni_scholarship_amount: int = 0


class OutcomeRequest(BaseModel):
    master_university_id: str = Field(min_length=1, max_length=50)
    enrolled_course: str = Field(min_length=1, max_length=255)
    intake: str = Field(min_length=1, max_length=50)
    degree_level: str = Field(min_length=1, max_length=50)


class StagedUpload(BaseModel):
    upload_id: str
    original_filename: str
    pii_redactions: int
    extracted_profile: dict[str, Any]
    extraction_error: str | None
    confirmed_profile: dict[str, Any] | None = None
    review_status: str
    alumni_id: str | None = None
    created_at: datetime


class BulkUploadItem(BaseModel):
    original_filename: str
    upload_id: str | None = None  # None = the file was rejected outright
    pii_redactions: int = 0
    extraction_error: str | None = None
    rejected_reason: str | None = None


class BulkUploadResult(BaseModel):
    items: list[BulkUploadItem]


class StoredAlumni(BaseModel):
    alumni_id: str
    upload_id: str
    master_university_id: str
    enrolled_course: str
    intake: str
    degree_level: str
    success_story: str
    embedding_synced: bool  # False = vector upsert failed, row is orphaned for retry


class GeneratedStory(BaseModel):
    story: str = Field(description="A short anonymized success-story narrative")


STORY_SYSTEM_PROMPT = """\
You write a short, anonymized success story (120-180 words) about a student
who was accepted to study abroad, from a structured profile. It will be
embedded for similarity search against future applicants.

Rules:
- NEVER invent or include a name, email, phone number, or any identifier —
  refer to the person only as "the student".
- Mention the concrete facts that make the precedent useful: previous major,
  CGPA, English proficiency (or MOI), work experience, study gap, budget,
  scholarship, visa-rejection history, and the accepted university, course
  and intake.
- Plain factual tone; no marketing language."""


_INSERT_STAGING = text("""
    INSERT INTO alumni_staging
        (upload_id, original_filename, redacted_text, pii_redactions,
         extracted_profile, extraction_error)
    VALUES
        (:upload_id, :original_filename, :redacted_text, :pii_redactions,
         CAST(:extracted_profile AS JSONB), :extraction_error)
    """)

_SELECT_STAGING_LIST = text("""
    SELECT upload_id, original_filename, pii_redactions, extracted_profile,
           extraction_error, confirmed_profile, review_status, alumni_id, created_at
    FROM alumni_staging
    WHERE review_status <> 'stored'
    ORDER BY created_at, upload_id
    """)

_SELECT_STAGING_ONE = text("""
    SELECT upload_id, original_filename, pii_redactions, extracted_profile,
           extraction_error, confirmed_profile, review_status, alumni_id, created_at
    FROM alumni_staging
    WHERE upload_id = :upload_id
    """)

_SAVE_REVIEW = text("""
    UPDATE alumni_staging
    SET confirmed_profile = CAST(:confirmed_profile AS JSONB),
        review_status = 'reviewed', reviewed_at = CURRENT_TIMESTAMP
    WHERE upload_id = :upload_id AND review_status <> 'stored'
    RETURNING upload_id
    """)

_INSERT_ALUMNI = text("""
    INSERT INTO alumni_profiles (
        alumni_id, master_university_id, enrolled_course, intake, degree_level,
        alumni_previous_major, alumni_cgpa, alumni_ielts_score, alumni_moi_accepted,
        alumni_work_experience_years, alumni_publications_count, alumni_study_gap_years,
        alumni_tuition_budget_paid, alumni_got_scholarship, alumni_scholarship_amount,
        alumni_original_pref_countries, alumni_visa_rejection_history,
        raw_success_story_text
    ) VALUES (
        :alumni_id, :master_university_id, :enrolled_course, :intake, :degree_level,
        :alumni_previous_major, :alumni_cgpa, :alumni_ielts_score, :alumni_moi_accepted,
        :alumni_work_experience_years, :alumni_publications_count, :alumni_study_gap_years,
        :alumni_tuition_budget_paid, :alumni_got_scholarship, :alumni_scholarship_amount,
        CAST(:alumni_original_pref_countries AS TEXT[]),
        CAST(:alumni_visa_rejection_history AS TEXT[]),
        :raw_success_story_text
    )
    """)

_MARK_STAGING_STORED = text("""
    UPDATE alumni_staging
    SET review_status = 'stored', alumni_id = :alumni_id, stored_at = CURRENT_TIMESTAMP
    WHERE upload_id = :upload_id
    """)

_MARK_ALUMNI_ORPHANED = text("""
    UPDATE alumni_profiles SET pinecone_status = 'orphaned'
    WHERE alumni_id = :alumni_id
    """)


def _parse_json(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    return json.loads(raw) if isinstance(raw, str) else dict(raw)


def _staged_upload(row: Any) -> StagedUpload:
    return StagedUpload(
        upload_id=row.upload_id,
        original_filename=row.original_filename,
        pii_redactions=row.pii_redactions,
        extracted_profile=_parse_json(row.extracted_profile) or {},
        extraction_error=row.extraction_error,
        confirmed_profile=_parse_json(row.confirmed_profile),
        review_status=row.review_status,
        alumni_id=row.alumni_id,
        created_at=row.created_at,
    )


async def bulk_upload(
    engine: AsyncEngine, settings: Settings, files: list[tuple[str, bytes]]
) -> BulkUploadResult:
    """Pass 1 + pass 2 per file; every outcome is reported, none aborts the batch."""
    llm = get_structured_llm(settings)
    items: list[BulkUploadItem] = []
    for filename, data in files:
        if len(data) > MAX_DOCUMENT_BYTES:
            items.append(
                BulkUploadItem(
                    original_filename=filename,
                    rejected_reason=f"file is {len(data)} bytes; the limit is {MAX_DOCUMENT_BYTES}",
                )
            )
            continue
        try:
            raw_text = await asyncio.to_thread(extract_document_text, filename, data)
        except Exception as exc:
            items.append(BulkUploadItem(original_filename=filename, rejected_reason=str(exc)))
            continue

        # PASS 1 — deterministic PII strip, before the LLM sees anything.
        # Only the redacted text survives past this line.
        redaction = redact_pii(raw_text)
        del raw_text

        # PASS 2 — structured extraction over the redacted text. A failure is
        # recorded on the staging row; review can proceed from a blank form.
        extraction_error: str | None = None
        extracted = ExtractedAlumniProfile()
        try:
            extracted = await extract_profile(llm, redaction.text)
        except LLMRateLimitError as exc:
            extraction_error = str(exc)

        upload_id = f"upl-{uuid4().hex[:12]}"
        async with engine.begin() as conn:
            await conn.execute(
                _INSERT_STAGING,
                {
                    "upload_id": upload_id,
                    "original_filename": filename,
                    "redacted_text": redaction.text,
                    "pii_redactions": redaction.redactions,
                    "extracted_profile": extracted.model_dump_json(),
                    "extraction_error": extraction_error,
                },
            )
        items.append(
            BulkUploadItem(
                original_filename=filename,
                upload_id=upload_id,
                pii_redactions=redaction.redactions,
                extraction_error=extraction_error,
            )
        )
    return BulkUploadResult(items=items)


async def list_pending(engine: AsyncEngine) -> list[StagedUpload]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_STAGING_LIST)).all()
    return [_staged_upload(row) for row in rows]


async def get_upload(engine: AsyncEngine, upload_id: str) -> StagedUpload:
    async with engine.connect() as conn:
        row = (await conn.execute(_SELECT_STAGING_ONE, {"upload_id": upload_id})).first()
    if row is None:
        raise UploadNotFoundError(upload_id)
    return _staged_upload(row)


async def save_review(
    engine: AsyncEngine, upload_id: str, profile: ConfirmedProfile
) -> StagedUpload:
    """Store the staff-confirmed profile. Free-text fields must be PII-clean."""
    text_fields = " ".join(
        [
            profile.alumni_previous_major,
            *profile.alumni_original_pref_countries,
            *profile.alumni_visa_rejection_history,
        ]
    )
    findings = scan_pii(text_fields)
    if findings:
        raise PiiInInputError("the confirmed profile", findings)

    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _SAVE_REVIEW,
                {"upload_id": upload_id, "confirmed_profile": profile.model_dump_json()},
            )
        ).first()
    if row is None:
        raise UploadNotFoundError(upload_id)
    return await get_upload(engine, upload_id)


def _story_user_prompt(profile: ConfirmedProfile, outcome: OutcomeRequest) -> str:
    """The story input is ONLY the confirmed profile + outcome — never documents."""
    return (
        "Confirmed anonymized profile:\n"
        f"{profile.model_dump_json(indent=2)}\n\n"
        "Accepted outcome:\n"
        f"{outcome.model_dump_json(indent=2)}"
    )


async def generate_success_story(
    llm: StructuredLLM, profile: ConfirmedProfile, outcome: OutcomeRequest
) -> str:
    try:
        result = await llm.generate_structured(
            system=STORY_SYSTEM_PROMPT,
            user=_story_user_prompt(profile, outcome),
            schema=GeneratedStory,
        )
    except LLMRateLimitError as exc:
        raise StoryGenerationError(
            f"story generation is rate-limited ({exc}) — retry the outcome call shortly"
        ) from exc
    story = result.story.strip()
    findings = scan_pii(story)
    if findings:
        # the exit guard: a story with PII-looking content is never stored
        raise PiiInInputError("the generated story", findings)
    return story


def _upsert_story_embedding_sync(settings: Settings, alumni_id: str, story: str) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    embeddings = pinecone.inference.embed(
        model=settings.pinecone_embed_model,
        inputs=[story],
        parameters={"input_type": "passage", "truncate": "END"},
    )
    pinecone.Index(settings.pinecone_alumni_index).upsert(
        vectors=[
            {
                "id": alumni_id,
                "values": embeddings[0].values,
                # the storage split, enforced: ONLY alumni_id in metadata.
                # GPA/IELTS/budget live in Postgres alone (CLAUDE.md).
                "metadata": {"alumni_id": alumni_id},
            }
        ]
    )


async def map_outcome(
    engine: AsyncEngine, settings: Settings, upload_id: str, outcome: OutcomeRequest
) -> StoredAlumni:
    """Finalize: story from the confirmed profile, then the storage split."""
    upload = await get_upload(engine, upload_id)
    if upload.review_status == "stored" and upload.alumni_id:
        raise AlreadyStoredError(upload_id, upload.alumni_id)
    if upload.confirmed_profile is None:
        raise NotReviewedError(upload_id)
    if not await universities.university_exists(engine, outcome.master_university_id):
        raise universities.UniversityNotFoundError(outcome.master_university_id)

    profile = ConfirmedProfile(**upload.confirmed_profile)
    llm = get_structured_llm(settings)
    story = await generate_success_story(llm, profile, outcome)

    alumni_id = f"alm-{uuid4().hex[:12]}"
    async with engine.begin() as conn:
        await conn.execute(
            _INSERT_ALUMNI,
            profile.model_dump()
            | outcome.model_dump()
            | {"alumni_id": alumni_id, "raw_success_story_text": story},
        )
        await conn.execute(_MARK_STAGING_STORED, {"upload_id": upload_id, "alumni_id": alumni_id})

    embedding_synced = True
    try:
        await asyncio.to_thread(_upsert_story_embedding_sync, settings, alumni_id, story)
    except Exception:  # the profile row survives; the vector is retried later
        embedding_synced = False
        async with engine.begin() as conn:
            await conn.execute(_MARK_ALUMNI_ORPHANED, {"alumni_id": alumni_id})

    return StoredAlumni(
        alumni_id=alumni_id,
        upload_id=upload_id,
        master_university_id=outcome.master_university_id,
        enrolled_course=outcome.enrolled_course,
        intake=outcome.intake,
        degree_level=outcome.degree_level,
        success_story=story,
        embedding_synced=embedding_synced,
    )
