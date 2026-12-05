"""Roll per-intake course data up into the university-level requirement fields.

The matching engine keeps university-level minimums (docs/adr-intake-based-courses.md),
but the intake data is narrative text per course. This service asks the same
extraction the scrape delta-check uses (metadata_delta.extract_metadata) about
EACH active intake, then combines the answers deterministically in code:

  numbers   -> the LOWEST stated value; 0 / not stated is ignored ("0" means unset)
  booleans  -> True if ANY intake says True (a False is never proposed)

The result is written straight to the university's requirement fields (no review
step -- the admin chose automatic): a number only when the field is empty or the new
value is LOWER, a boolean only when it becomes True. Every write is kept in the
university_metadata_staging history. It runs after each page of a run, so the
fields fill in one page at a time.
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
    fields_applied: list[str]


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


def merge_with_current(current: dict[str, Any], found: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """What changes live: a number only when the field is empty/0 or the new one is
    LOWER; a boolean only when it becomes True."""
    delta: dict[str, dict[str, Any]] = {}
    for field, value in found.items():
        have = current.get(field)
        if field in _BOOL_FIELDS:
            if value is True and have is not True:
                delta[field] = {"current": have, "proposed": True}
        elif not have or value < have:
            delta[field] = {"current": have, "proposed": value}
    return delta


async def apply_for_intakes(
    engine: AsyncEngine, llm: StructuredLLM, university_id: str, intakes: list[dict[str, Any]]
) -> RollupReport:
    """Reads the facts out of these intakes and writes them straight to the
    university's requirement fields by the rule above. Called after every page
    of a run, so the fields fill in one page at a time."""
    async with engine.connect() as conn:
        current_row = (await conn.execute(_SELECT_CURRENT, {"uid": university_id})).scalar()
    current: dict[str, Any] = dict(current_row or {})
    unique: dict[str, str] = {}
    for data in intakes:
        body = intake_text(data)
        if body:
            unique.setdefault(hashlib.sha256(body.encode()).hexdigest(), body)
    extracted: list[dict[str, Any]] = []
    for body in unique.values():
        result = await metadata_delta.extract_metadata(llm, current, body)
        extracted.append(result.model_dump(exclude_none=True))
    delta = merge_with_current(current, combine(extracted))
    applied = await metadata_delta.apply_fields_directly(engine, university_id, delta, llm.model)
    return RollupReport(
        intakes_considered=len(intakes), intakes_extracted=len(unique), fields_applied=applied
    )


async def rollup(engine: AsyncEngine, llm: StructuredLLM, university_id: str) -> RollupReport:
    """The same over every active intake (the "Fill from courses" button)."""
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_INTAKES, {"uid": university_id})).all()
    datas = [r[0] if isinstance(r[0], dict) else json.loads(r[0]) for r in rows]
    return await apply_for_intakes(engine, llm, university_id, datas)
