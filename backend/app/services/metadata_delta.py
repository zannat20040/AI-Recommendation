"""Delta-check LLM call: extract university_metadata values from scraped content.

The extraction runs against the current university_metadata row and produces a
field-level delta {field: {"current": ..., "proposed": ...}}. The delta is
stored in university_metadata_staging — the live row is NEVER updated here;
applying the delta is the Sprint 3 cutover action.
"""

import json
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services.llm import StructuredLLM

MAX_DELTA_CHECK_CHARS = 150_000


class ExtractedUniversityMetadata(BaseModel):
    """Metadata values found in scraped content. None = not stated on the pages."""

    min_ielts_required: float | None = Field(
        default=None, description="Minimum overall IELTS band required for admission"
    )
    min_pte_required: int | None = Field(
        default=None, description="Minimum PTE Academic score required"
    )
    min_ielts_equivalent_required: int | None = Field(
        default=None, description="Minimum internal-test IELTS-equivalent score required"
    )
    min_cgpa_required: float | None = Field(
        default=None, description="Minimum CGPA required (on the scale stated by the university)"
    )
    moi_allowed: bool | None = Field(
        default=None, description="Whether a Medium of Instruction letter is accepted"
    )
    ielts_equivalent_allowed: bool | None = Field(
        default=None, description="Whether IELTS-equivalent tests are accepted"
    )
    average_tuition_fee_annual_gbp: int | None = Field(
        default=None, description="Average annual international tuition fee in GBP"
    )
    average_living_cost_annual_gbp: int | None = Field(
        default=None, description="Average annual living cost in GBP"
    )
    scholarship_available: bool | None = Field(
        default=None, description="Whether scholarships are available to international students"
    )
    max_study_gap_years: int | None = Field(
        default=None, description="Maximum acceptable study gap in years"
    )


EXTRACTION_SYSTEM_PROMPT = """\
You extract admission and cost metadata for a university from scraped website content.

Rules:
- Report a value ONLY when the content states it explicitly. Never guess, infer,
  or carry over the current value; leave a field null when the pages do not state it.
- Fees and living costs are annual figures in GBP. If the content gives a range,
  report the midpoint rounded to the nearest 100.
- min_ielts_required is the overall band for standard undergraduate/postgraduate
  entry, not a pre-sessional or department-specific exception.
- The current stored metadata is provided for context only — do not echo it back
  for fields the content does not mention."""


async def extract_metadata(
    llm: StructuredLLM, current_metadata: dict[str, Any], content: str
) -> ExtractedUniversityMetadata:
    return await llm.generate_structured(
        system=EXTRACTION_SYSTEM_PROMPT,
        user=(
            "Current stored metadata (context only):\n"
            f"{json.dumps(current_metadata, default=str)}\n\n"
            "Scraped website content:\n"
            f"{content[:MAX_DELTA_CHECK_CHARS]}"
        ),
        schema=ExtractedUniversityMetadata,
    )


def compute_metadata_delta(
    current: dict[str, Any], extracted: ExtractedUniversityMetadata
) -> dict[str, dict[str, Any]]:
    """Field-level delta: only fields the content stated AND that differ from live."""
    delta: dict[str, dict[str, Any]] = {}
    for field, proposed in extracted.model_dump(exclude_none=True).items():
        if current.get(field) != proposed:
            delta[field] = {"current": current.get(field), "proposed": proposed}
    return delta


_INSERT_STAGED_DELTA = text("""
    INSERT INTO university_metadata_staging
        (master_university_id, proposed_changes, model_used, error)
    VALUES (:master_university_id, CAST(:proposed_changes AS JSONB), :model_used, :error)
    RETURNING id
    """)


async def store_staged_delta(
    engine: AsyncEngine,
    master_university_id: str,
    delta: dict[str, dict[str, Any]],
    model_used: str,
    error: str | None = None,
) -> int:
    """Persist a delta-check outcome. error != None records a failed run (delta is {})."""
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _INSERT_STAGED_DELTA,
                {
                    "master_university_id": master_university_id,
                    "proposed_changes": json.dumps(delta),
                    "model_used": model_used,
                    "error": error,
                },
            )
        ).one()
    return int(row.id)


# ── field-level delta review ─────────────────────────────────
# A review never mutates the LLM's row: it stores a NEW staging row with only
# the accepted fields (values possibly edited). Cutover always applies the
# newest unapplied delta, so the reviewed row becomes the cutover candidate
# and the original stays for audit — no schema change, newest-wins does the
# work. Rejecting every field stores an empty delta: cutover then applies
# no metadata at all.


class DeltaNotFoundError(Exception):
    def __init__(self, delta_id: int) -> None:
        super().__init__(f"staged delta {delta_id} does not exist for this university")


class DeltaNotReviewableError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)


class DeltaReviewValidationError(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class ReviewedDelta(BaseModel):
    id: int
    reviewed_from_id: int
    proposed_changes: dict[str, dict[str, Any]]
    model_used: str


_SELECT_NEWEST_DELTA_FOR_REVIEW = text("""
    SELECT id, proposed_changes, model_used, error, applied_at
    FROM university_metadata_staging
    WHERE master_university_id = :master_university_id
    ORDER BY id DESC
    LIMIT 1
    """)


async def review_delta(
    engine: AsyncEngine,
    master_university_id: str,
    delta_id: int,
    accepted: dict[str, Any],
) -> ReviewedDelta:
    """Store the admin's field-level review of the newest staged delta.

    `accepted` maps field -> final proposed value (edited or as proposed);
    any field of the original delta NOT present is rejected. Values are
    type-coerced through ExtractedUniversityMetadata, so an edited "16000"
    lands as an int and "true" as a bool — or 422s if it can't.
    """
    async with engine.begin() as conn:
        row = (
            (
                await conn.execute(
                    _SELECT_NEWEST_DELTA_FOR_REVIEW,
                    {"master_university_id": master_university_id},
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise DeltaNotFoundError(delta_id)
        if row["id"] != delta_id:
            raise DeltaNotReviewableError(
                f"delta {delta_id} is not the newest staged delta (newest is "
                f"{row['id']}) — only the newest delta is ever a cutover "
                "candidate, so only it can be reviewed"
            )
        if row["applied_at"] is not None:
            raise DeltaNotReviewableError(f"delta {delta_id} already went live via cutover")
        if row["error"] is not None:
            raise DeltaNotReviewableError(
                f"delta {delta_id} records a failed delta check — re-scrape instead of reviewing"
            )

        raw = row["proposed_changes"]
        original: dict[str, dict[str, Any]] = json.loads(raw) if isinstance(raw, str) else raw
        unknown = sorted(set(accepted) - set(original))
        if unknown:
            raise DeltaReviewValidationError(
                f"fields {unknown} are not part of delta {delta_id} — a review can "
                "only accept, edit or reject the fields the delta proposed"
            )
        if any(value is None for value in accepted.values()):
            raise DeltaReviewValidationError(
                "accepted fields need a value — omit a field to reject it"
            )
        try:
            coerced = ExtractedUniversityMetadata(**accepted).model_dump()
        except ValidationError as exc:
            raise DeltaReviewValidationError(
                "; ".join(
                    f"{'.'.join(str(p) for p in issue['loc'])}: {issue['msg']}"
                    for issue in exc.errors()
                )
            ) from exc

        reviewed_changes = {
            field: {"current": original[field]["current"], "proposed": coerced[field]}
            for field in accepted
        }
        model_used = f"admin-review of #{delta_id} via {row['model_used']}"[:100]
        inserted = (
            await conn.execute(
                _INSERT_STAGED_DELTA,
                {
                    "master_university_id": master_university_id,
                    "proposed_changes": json.dumps(reviewed_changes),
                    "model_used": model_used,
                    "error": None,
                },
            )
        ).one()
    return ReviewedDelta(
        id=int(inserted.id),
        reviewed_from_id=delta_id,
        proposed_changes=reviewed_changes,
        model_used=model_used,
    )
