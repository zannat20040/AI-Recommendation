"""Roll per-intake course data up into the university-level requirement fields.

The matching engine keeps university-level minimums (docs/adr-intake-based-courses.md),
but the intake data is narrative text per course. This service asks the same
extraction the scrape delta-check uses (metadata_delta.extract_metadata) about
EACH active intake, then combines the answers deterministically in code:

  numbers   -> the LOWEST stated value; 0 / not stated is ignored ("0" means unset)
  booleans  -> True if ANY intake says True (a False is never proposed)

The combined result goes through the normal fact-check queue
(university_metadata_staging); nothing here touches the live row.
"""

import hashlib
import json
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import metadata_delta
from app.services.llm import StructuredLLM

_NARRATIVE_KEYS = (
    "english_requirement",
    "academic_requirement",
    "country_specific_requirement",
    "additional_requirements",
    "fees",
    "tuition_annual_gbp",
)
_BOOL_FIELDS = ("moi_allowed", "ielts_equivalent_allowed", "scholarship_available")
_NUMERIC_FIELDS = (
    "min_ielts_required",
    "min_pte_required",
    "min_ielts_equivalent_required",
    "min_cgpa_required",
    "max_study_gap_years",
    "average_tuition_fee_annual_gbp",
    "average_living_cost_annual_gbp",
)

_SELECT_INTAKES = text("""
    SELECT ci.data FROM course_intake ci
    JOIN course c ON c.id = ci.course_id
    WHERE c.master_university_id = :uid AND ci.status = 'active'
""")
_SELECT_CURRENT = text(
    "SELECT to_jsonb(m) FROM university_metadata m WHERE master_university_id = :uid"
)


class RollupReport(BaseModel):
    intakes_considered: int
    intakes_extracted: int
    fields_proposed: list[str]


def intake_text(data: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in _NARRATIVE_KEYS:
        value = data.get(key)
        if value not in (None, "", []):
            parts.append(f"{key}: {value}")
    scholarships = data.get("scholarships") or []
    if scholarships:
        parts.append(f"scholarships: {json.dumps(scholarships, default=str)}")
    elif data.get("no_scholarship"):
        parts.append("scholarships: none available for this intake")
    return "\n".join(parts)


def combine(per_intake: list[dict[str, Any]]) -> dict[str, Any]:
    """Lowest non-zero number; True if any intake says True."""
    out: dict[str, Any] = {}
    for field in _NUMERIC_FIELDS:
        values = [v[field] for v in per_intake if v.get(field)]
        if values:
            out[field] = min(values)
    for field in _BOOL_FIELDS:
        if any(v.get(field) is True for v in per_intake):
            out[field] = True
    return out


async def rollup(engine: AsyncEngine, llm: StructuredLLM, university_id: str) -> RollupReport:
    """LLMRateLimitError propagates; nothing is staged unless every extraction
    finished, so a quota failure leaves the fact-check queue as it was."""
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_INTAKES, {"uid": university_id})).all()
        current_row = (await conn.execute(_SELECT_CURRENT, {"uid": university_id})).scalar()
    current: dict[str, Any] = dict(current_row or {})

    texts = [intake_text(r[0] if isinstance(r[0], dict) else json.loads(r[0])) for r in rows]
    unique: dict[str, str] = {}
    for body in texts:
        if body:
            unique.setdefault(hashlib.sha256(body.encode()).hexdigest(), body)

    extracted: list[dict[str, Any]] = []
    for body in unique.values():
        result = await metadata_delta.extract_metadata(llm, current, body)
        extracted.append(result.model_dump(exclude_none=True))

    combined = metadata_delta.ExtractedUniversityMetadata(**combine(extracted))
    delta = metadata_delta.compute_metadata_delta(current, combined)
    if delta:
        await metadata_delta.store_staged_delta(engine, university_id, delta, llm.model)
    return RollupReport(
        intakes_considered=len(rows),
        intakes_extracted=len(unique),
        fields_proposed=sorted(delta),
    )
