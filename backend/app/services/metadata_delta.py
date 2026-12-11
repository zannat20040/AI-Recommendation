"""Delta-check LLM call: extract university_metadata values from scraped content.

The extraction runs against the current university_metadata row and produces a
field-level delta {field: {"current": ..., "proposed": ...}}. Each field of the
delta is stored as its OWN row in university_metadata_staging (one row per
field, see migration c4d8f26b91a3) -- the live row is NEVER updated here;
applying a field is either an automatic (no-conflict) cutover action or an
explicit admin resolution via resolve_pending_field.
"""

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import approved_corpus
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


# Phase 1 scope: available_intakes/available_degrees are deliberately NOT here
# yet -- they stay manual-only (see UniversityRequirementsPatch) until a later
# phase deliberately extends extraction to them.
ALLOWED_METADATA_FIELDS = frozenset(ExtractedUniversityMetadata.model_fields)


EXTRACTION_SYSTEM_PROMPT = """\
You extract admission and cost metadata for a university from scraped website content.

Rules:
- Report a value ONLY when the content states it explicitly. Never guess, infer,
  or carry over the current value; leave a field null when the pages do not state it.
- Fees and living costs are annual figures in GBP. If the content gives a range,
  report the midpoint rounded to the nearest 100.
- min_ielts_required is the overall band for standard undergraduate/postgraduate
  entry, not a pre-sessional or department-specific exception.
- min_cgpa_required is the university's own STANDARD academic requirement, on
  the scale the university itself states it in (e.g. out of 4.0/5.0/10.0).
  Many course pages include a country-specific admissions table (e.g.
  "Showing requirements for Bangladesh... Bachelors degree at 63%-68%...
  we may sometimes accept... at 58%-63%") -- these are percentage marks
  from a DIFFERENT country's own grading scale, not a CGPA, and the lower
  "sometimes accept" figure is an exception, not the standard requirement.
  Never report a percentage-table figure (from any country-specific
  section) as min_cgpa_required; leave it null unless the content states
  an actual CGPA figure directly.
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


def _parse_change(raw: Any) -> dict[str, Any]:
    return json.loads(raw) if isinstance(raw, str) else dict(raw)


_INSERT_STAGED_FIELD = text("""
    INSERT INTO university_metadata_staging
        (master_university_id, field_name, proposed_changes, model_used, error)
    VALUES (:master_university_id, :field_name, CAST(:proposed_changes AS JSONB),
            :model_used, :error)
    RETURNING id
    """)

# a newer proposal for a field always pre-empts an older, still-unresolved one
_SUPERSEDE_PENDING_FIELDS = text("""
    UPDATE university_metadata_staging SET superseded_at = CURRENT_TIMESTAMP
    WHERE master_university_id = :master_university_id
      AND field_name = ANY(:field_names)
      AND applied_at IS NULL AND superseded_at IS NULL
    """)


async def store_staged_delta(
    engine: AsyncEngine,
    master_university_id: str,
    delta: dict[str, dict[str, Any]],
    model_used: str,
    error: str | None = None,
) -> list[int]:
    """Persist a delta-check outcome as one row per proposed field.

    error != None records a whole-run failure (nothing was extracted): a
    single field_name-IS-NULL row, since a failed extraction has no specific
    field to attach to (`delta` is expected to be {} in this case). Otherwise,
    one row is inserted per field in `delta`, after superseding any existing
    pending (unapplied, unsuperseded) row for that same field -- a newer
    proposal always pre-empts an older, unresolved one rather than stacking
    up alongside it.
    """
    async with engine.begin() as conn:
        if error is not None:
            row = (
                await conn.execute(
                    _INSERT_STAGED_FIELD,
                    {
                        "master_university_id": master_university_id,
                        "field_name": None,
                        "proposed_changes": json.dumps({}),
                        "model_used": model_used,
                        "error": error,
                    },
                )
            ).one()
            return [int(row.id)]

        if not delta:
            return []

        fields = sorted(delta)
        await conn.execute(
            _SUPERSEDE_PENDING_FIELDS,
            {"master_university_id": master_university_id, "field_names": fields},
        )
        ids: list[int] = []
        for field in fields:
            row = (
                await conn.execute(
                    _INSERT_STAGED_FIELD,
                    {
                        "master_university_id": master_university_id,
                        "field_name": field,
                        "proposed_changes": json.dumps(delta[field]),
                        "model_used": model_used,
                        "error": None,
                    },
                )
            ).one()
            ids.append(int(row.id))
    return ids


# ── per-field resolution: keep-current / accept-proposed / edit-custom ──────
# Unlike the old whole-delta review, this acts on ONE pending field-row and
# applies live immediately -- there is no separate "apply at the next
# cutover" step for a human decision.


class DeltaNotFoundError(Exception):
    def __init__(self, field_row_id: int) -> None:
        super().__init__(f"pending field-row {field_row_id} does not exist for this university")


class DeltaNotReviewableError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)


class DeltaReviewValidationError(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class ResolvedField(BaseModel):
    field_row_id: int
    field_name: str
    action: Literal["keep", "accept", "edit"]
    applied_value: Any = None  # the value now live; None for "keep" (nothing changed)


_SELECT_FIELD_ROW_FOR_RESOLUTION = text("""
    SELECT id, field_name, proposed_changes, applied_at, superseded_at
    FROM university_metadata_staging
    WHERE id = :id AND master_university_id = :master_university_id
    FOR UPDATE
    """)

_STAMP_FIELD_ROW_APPLIED = text("""
    UPDATE university_metadata_staging SET applied_at = CURRENT_TIMESTAMP
    WHERE id = :id
    """)

_SUPERSEDE_FIELD_ROW = text("""
    UPDATE university_metadata_staging SET superseded_at = CURRENT_TIMESTAMP
    WHERE id = :id
    """)

_INSERT_HUMAN_OVERRIDE = text("""
    INSERT INTO university_metadata_staging
        (master_university_id, field_name, proposed_changes, model_used, applied_at)
    VALUES (:master_university_id, :field_name, CAST(:proposed_changes AS JSONB),
            :model_used, CURRENT_TIMESTAMP)
    RETURNING id
    """)


def _update_one_field_statement(field: str) -> Any:
    """Dynamic single-column UPDATE; `field` MUST already be validated against
    ALLOWED_METADATA_FIELDS by the caller before this is built."""
    return text(
        f"UPDATE university_metadata SET {field} = :value, last_updated = CURRENT_TIMESTAMP "
        "WHERE master_university_id = :master_university_id"
    )


async def resolve_pending_field(
    engine: AsyncEngine,
    master_university_id: str,
    field_row_id: int,
    action: Literal["keep", "accept", "edit"],
    edited_value: Any = None,
) -> ResolvedField:
    """Resolve one held-back (conflicting) field, live right away.

    keep   -- mark the pending row superseded; the live value is untouched.
    accept -- apply the row's own proposed value to the live row immediately,
              stamping applied_at on this SAME row (the value going live
              already matches what's on record as proposed, so nothing new
              needs recording).
    edit   -- apply an admin-supplied value instead of what was proposed. The
              original row is superseded (its proposal was never actually
              used) and a NEW row is inserted recording the human's actual
              value, applied immediately -- this never mutates the original
              row, so what the AI proposed and what a human actually decided
              both stay in history.
    """
    async with engine.begin() as conn:
        row = (
            (
                await conn.execute(
                    _SELECT_FIELD_ROW_FOR_RESOLUTION,
                    {"id": field_row_id, "master_university_id": master_university_id},
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise DeltaNotFoundError(field_row_id)
        if row["field_name"] is None:
            raise DeltaNotReviewableError(
                f"field-row {field_row_id} has no field_name -- it records a delta-check "
                "failure or a fully-rejected review, not a pending field"
            )
        if row["applied_at"] is not None:
            raise DeltaNotReviewableError(f"field-row {field_row_id} already went live")
        if row["superseded_at"] is not None:
            raise DeltaNotReviewableError(f"field-row {field_row_id} was already superseded")

        field = row["field_name"]
        change = _parse_change(row["proposed_changes"])

        if action == "keep":
            await conn.execute(_SUPERSEDE_FIELD_ROW, {"id": field_row_id})
            return ResolvedField(field_row_id=field_row_id, field_name=field, action="keep")

        if action == "accept":
            value = change["proposed"]
            await conn.execute(
                _update_one_field_statement(field),
                {"value": value, "master_university_id": master_university_id},
            )
            await conn.execute(_STAMP_FIELD_ROW_APPLIED, {"id": field_row_id})
            result = ResolvedField(
                field_row_id=field_row_id, field_name=field, action="accept", applied_value=value
            )
        elif action == "edit":
            if edited_value is None:
                raise DeltaReviewValidationError(
                    "edit requires a value -- use keep to leave the live value untouched, "
                    "or the manual-edit card to explicitly clear a field to null"
                )
            try:
                coerced = ExtractedUniversityMetadata(**{field: edited_value}).model_dump()[field]
            except ValidationError as exc:
                raise DeltaReviewValidationError(
                    "; ".join(f"{field}: {issue['msg']}" for issue in exc.errors())
                ) from exc
            await conn.execute(
                _update_one_field_statement(field),
                {"value": coerced, "master_university_id": master_university_id},
            )
            await conn.execute(_SUPERSEDE_FIELD_ROW, {"id": field_row_id})
            inserted = (
                await conn.execute(
                    _INSERT_HUMAN_OVERRIDE,
                    {
                        "master_university_id": master_university_id,
                        "field_name": field,
                        "proposed_changes": json.dumps(
                            {"current": change["current"], "proposed": coerced}
                        ),
                        "model_used": f"admin override of field-row #{field_row_id}"[:100],
                    },
                )
            ).one()
            result = ResolvedField(
                field_row_id=int(inserted.id),
                field_name=field,
                action="edit",
                applied_value=coerced,
            )
        else:
            raise ValueError(f"unknown action {action!r}")

    # 2026-10: outside the transaction above (own separate concern, same
    # reasoning as cutover.py's own call site) -- accept/edit just wrote a
    # real field live; if it's one of the 4 requirement fields, any
    # previously-approved recommendation for this university whose own
    # requirement snapshot no longer matches reality gets auto-orphaned.
    # See approved_corpus.orphan_stale_approved_recommendations' own
    # docstring. "keep" never reaches here (it returned above -- the live
    # value was never touched).
    if field in approved_corpus.REQUIREMENT_FIELDS:
        await approved_corpus.orphan_stale_approved_recommendations(engine, master_university_id)
    return result


# ── automatic decisions (no human needed for the clear cases) ─────────────


def auto_decision(current: Any, proposed: Any) -> Literal["accept", "keep"] | None:
    """The owner's rules for a new scraped value against the saved one:
    - yes/no: a TRUE always wins; a false never decides on its own (None = a human looks);
    - numbers: 0 is ignored, any other value is accepted, and when both are set the LOWER
      one wins (a minimum requirement is the smallest the university states).
    Returns None when a person has to decide."""
    if isinstance(proposed, bool):
        return "accept" if proposed else None
    if isinstance(proposed, int | float):
        if proposed == 0:
            return "keep"
        if isinstance(current, bool) or not isinstance(current, int | float) or current == 0:
            return "accept"
        return "accept" if proposed < current else "keep"
    return None


async def auto_resolve(
    engine: AsyncEngine,
    master_university_id: str,
    delta: dict[str, dict[str, Any]],
    ids: list[int],
) -> list[int]:
    """Applies auto_decision to freshly staged fields (`ids` follow sorted(delta)).
    Returns the ids still waiting for a person."""
    waiting: list[int] = []
    for field, row_id in zip(sorted(delta), ids, strict=False):
        change = delta[field]
        decision = auto_decision(change.get("current"), change.get("proposed"))
        if decision is None:
            waiting.append(row_id)
            continue
        await resolve_pending_field(engine, master_university_id, row_id, decision)
    return waiting
