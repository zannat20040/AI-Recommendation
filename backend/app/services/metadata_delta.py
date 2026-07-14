"""Delta-check LLM call: extract university_metadata values from scraped content.

The extraction runs against the current university_metadata row and produces a
field-level delta {field: {"current": ..., "proposed": ...}}. The delta is
stored in university_metadata_staging — the live row is NEVER updated here;
applying the delta is the Sprint 3 cutover action.
"""

import json
from typing import Any

from anthropic import AsyncAnthropic
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings

MAX_DELTA_CHECK_CHARS = 150_000


class DeltaCheckNotConfiguredError(Exception):
    def __init__(self) -> None:
        super().__init__("ANTHROPIC_API_KEY is not configured")


class DeltaCheckError(Exception):
    pass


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
    settings: Settings, current_metadata: dict[str, Any], content: str
) -> ExtractedUniversityMetadata:
    if not settings.anthropic_api_key:
        raise DeltaCheckNotConfiguredError()
    client = AsyncAnthropic(api_key=settings.anthropic_api_key)
    response = await client.messages.parse(
        model=settings.anthropic_model,
        max_tokens=16000,
        thinking={"type": "adaptive"},
        system=EXTRACTION_SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": (
                    "Current stored metadata (context only):\n"
                    f"{json.dumps(current_metadata, default=str)}\n\n"
                    "Scraped website content:\n"
                    f"{content[:MAX_DELTA_CHECK_CHARS]}"
                ),
            }
        ],
        output_format=ExtractedUniversityMetadata,
    )
    if response.stop_reason == "refusal" or response.parsed_output is None:
        raise DeltaCheckError(f"delta-check produced no parsed output ({response.stop_reason})")
    return response.parsed_output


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
    INSERT INTO university_metadata_staging (master_university_id, proposed_changes, model_used)
    VALUES (:master_university_id, CAST(:proposed_changes AS JSONB), :model_used)
    RETURNING id
    """)


async def store_staged_delta(
    engine: AsyncEngine,
    master_university_id: str,
    delta: dict[str, dict[str, Any]],
    model_used: str,
) -> int:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _INSERT_STAGED_DELTA,
                {
                    "master_university_id": master_university_id,
                    "proposed_changes": json.dumps(delta),
                    "model_used": model_used,
                },
            )
        ).one()
    return int(row.id)
