"""Roll per-intake course data up into the university-level requirement fields.

The matching engine keeps university-level minimums (docs/adr-intake-based-courses.md),
but the intake data is narrative text per course. This service asks the same
extraction the scrape delta-check uses (metadata_delta.extract_metadata) about
EACH active intake, then combines the answers deterministically in code:

  numbers   -> the LOWEST stated value; 0 / not stated is ignored ("0" means unset)
  booleans  -> True if ANY intake says True (a False is never proposed)

Nothing here writes the live fields. The result is saved as a pending proposal in
university_metadata_staging, where the admin accepts, edits or rejects it: a number
only when the field is empty or the new value is LOWER, a boolean only when it
becomes True.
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

_SELECT_CURRENT = text(
    "SELECT to_jsonb(m) FROM university_metadata m WHERE master_university_id = :uid"
)
_SELECT_PENDING = text(
    "SELECT field_name, proposed_changes FROM university_metadata_staging "
    "WHERE master_university_id = :uid AND field_name IS NOT NULL "
    "AND applied_at IS NULL AND superseded_at IS NULL"
)


class RollupReport(BaseModel):
    intakes_considered: int
    intakes_extracted: int
    fields_staged: list[str]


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
    """What would change: a number only when the field is empty/0 or the new one is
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


async def stage_for_intakes(
    engine: AsyncEngine, llm: StructuredLLM, university_id: str, intakes: list[dict[str, Any]]
) -> RollupReport:
    """Reads the facts out of these intakes and saves them as proposals; the clear ones
    (true, a non-zero number, a lower minimum) are applied by metadata_delta.auto_resolve.
    A value already waiting for review counts as known, so a later page with a
    higher number never replaces a lower one that is still waiting."""
    async with engine.connect() as conn:
        current_row = (await conn.execute(_SELECT_CURRENT, {"uid": university_id})).scalar()
        pending_rows = (await conn.execute(_SELECT_PENDING, {"uid": university_id})).all()
    current: dict[str, Any] = dict(current_row or {})
    pending = {r[0]: r[1]["proposed"] for r in pending_rows if "proposed" in (r[1] or {})}
    unique: dict[str, str] = {}
    for data in intakes:
        body = intake_text(data)
        if body:
            unique.setdefault(hashlib.sha256(body.encode()).hexdigest(), body)
    extracted: list[dict[str, Any]] = []
    for body in unique.values():
        result = await metadata_delta.extract_metadata(llm, current, body)
        extracted.append(result.model_dump(exclude_none=True))
    delta = merge_with_current({**current, **pending}, combine(extracted))
    for field, change in delta.items():
        change["current"] = current.get(field)
    if delta:
        ids = await metadata_delta.store_staged_delta(engine, university_id, delta, llm.model)
        await metadata_delta.auto_resolve(engine, university_id, delta, ids)
    return RollupReport(
        intakes_considered=len(intakes), intakes_extracted=len(unique), fields_staged=sorted(delta)
    )
