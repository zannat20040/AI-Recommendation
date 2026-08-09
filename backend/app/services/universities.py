import json
import re
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

import pycountry
from pydantic import BaseModel, Field, model_validator
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import search_cache


class UniversityAlreadyExistsError(Exception):
    def __init__(self, master_university_id: str) -> None:
        super().__init__(f"university {master_university_id!r} already exists")
        self.master_university_id = master_university_id


class UniversityNotFoundError(Exception):
    def __init__(self, master_university_id: str) -> None:
        super().__init__(f"university {master_university_id!r} does not exist")
        self.master_university_id = master_university_id


class InvalidCountryError(Exception):
    def __init__(self, value: str) -> None:
        super().__init__(f"{value!r} is not a recognized country name")
        self.value = value


# "UK" is common enough to support explicitly: it isn't a real ISO code (that's "GB"),
# so pycountry.lookup() doesn't recognize it, and it's too short (2 chars) to safely
# route through the fuzzy tier below without reopening the false-positive problem that
# tier exists to avoid (see the "ab"/"zz"/"q" cases in validate_country_name's tests).
#
# The other 5 entries are real, verified gaps (Sprint 9 Excel-import, 2026-07-30):
# pycountry's lookup() AND search_fuzzy() BOTH fail on these common English names,
# not just one tier -- real-checked against the installed pycountry 26.2.16, not
# assumed. Each maps to that exact package's current canonical name:
# - "turkey" -> official UN rename, 2022 (pycountry's own name is now "Türkiye" --
#   neither lookup() nor fuzzy search bridges the old common name to it at all).
# - "swaziland" -> official rename, 2018 ("Eswatini").
# - "cape verde" -> official rename, 2013 ("Cabo Verde").
# - "ivory coast" / "burma" -> long-standing common English names for
#   "Côte d'Ivoire" / "Myanmar" that pycountry's fuzzy tier doesn't reach either.
# Real-checked systematically against ~20 other common/informal names (Holland,
# Russia, Burma's neighbors, renamed states like Macedonia/Czech Republic) --
# those already resolve correctly via lookup()/fuzzy without needing an alias;
# this is not a blind patch of only the 2 originally-reported failures.
_KNOWN_ALIASES = {
    "uk": "United Kingdom",
    # Derived from pycountry itself (by ISO alpha-2), not hardcoded as a
    # literal accented string -- self-updating if pycountry's own data
    # changes again, and avoids a source file carrying a literal non-ASCII
    # value that a future copy/paste or encoding mishap could corrupt.
    "turkey": pycountry.countries.get(alpha_2="TR").name,
    "swaziland": "Eswatini",
    "cape verde": "Cabo Verde",
    "ivory coast": pycountry.countries.get(alpha_2="CI").name,
    "burma": "Myanmar",
}

# "St. X"/"St X" is a common real-world abbreviation for "Saint X" -- real-
# checked against all 7 actual Saint-prefixed pycountry names (Saint Kitts and
# Nevis, Saint Lucia, Saint Vincent and the Grenadines, Saint Helena Ascension
# and Tristan da Cunha, Saint Pierre and Miquelon, Saint Martin (French part),
# Saint Barthélemy): EVERY one fails both lookup() and search_fuzzy() when
# abbreviated, not just Saint Kitts. A general prefix expansion covers all 7
# (and any future one) instead of hardcoding 7 aliases. Requires a space (or
# period+space) after "st" so it never touches an unrelated word that merely
# starts with those two letters.
_ST_ABBREVIATION = re.compile(r"^st\.?\s+", re.IGNORECASE)


def validate_country_name(value: str) -> str:
    """Resolve a free-text country name to its canonical form, or raise InvalidCountryError.

    Precise match first (handles official/common names, alpha-2/3, numeric codes),
    then a fuzzy fallback for informal aliases ("Russia", "Holland") that lookup() misses.
    Fuzzy matching alone false-positives on very short garbage strings, so anything
    under 3 characters is rejected outright before the fuzzy tier runs.
    """
    trimmed = value.strip()
    alias = _KNOWN_ALIASES.get(trimmed.lower())
    if alias:
        return alias
    if len(trimmed) < 3:
        raise InvalidCountryError(value)
    expanded = _ST_ABBREVIATION.sub("Saint ", trimmed)
    try:
        return pycountry.countries.lookup(expanded).name
    except LookupError:
        pass
    try:
        return pycountry.countries.search_fuzzy(expanded)[0].name
    except LookupError:
        raise InvalidCountryError(value) from None


def _check_requirement_ranges(
    *,
    min_ielts_required: float | None,
    min_pte_required: int | None,
    min_ielts_equivalent_required: int | None,
    min_cgpa_required: float | None,
    max_study_gap_years: int | None,
) -> None:
    """Shared bound checks for the requirement fields, enforced identically at
    creation time (UniversityCreate) and admin correction time
    (UniversityRequirementsPatch) so a value can't slip in out-of-range via
    either path. Each model's own _validate_ranges calls this with its fields.
    """
    if min_ielts_required is not None:
        v = min_ielts_required
        if not (0 <= v <= 9) or abs(v * 2 - round(v * 2)) > 1e-9:
            raise ValueError("min_ielts_required must be between 0 and 9, in 0.5 increments")
    if min_pte_required is not None:
        if not (10 <= min_pte_required <= 90):
            raise ValueError("min_pte_required must be a whole number between 10 and 90")
    if min_ielts_equivalent_required is not None:
        if not (0 <= min_ielts_equivalent_required <= 9):
            raise ValueError("min_ielts_equivalent_required must be between 0 and 9")
    if min_cgpa_required is not None:
        # No cgpa_scale is tracked at the university level (unlike the student
        # widget, which pairs a cgpa with an explicit scale) -- real values seen
        # in practice span 4.0/5.0/10.0-point scales and 100-point percentage
        # equivalents, so this is a deliberately loose sanity bound (catches a
        # typo like -5 or 9999, not a precise per-scale check) rather than a
        # true range validator.
        if not (0 < min_cgpa_required <= 100):
            raise ValueError("min_cgpa_required must be between 0 and 100 (exclusive of 0)")
    if max_study_gap_years is not None:
        # A gap of 0 is a real, common policy value (no gap allowed) so unlike
        # cgpa this bound is inclusive of 0. 20 is a generous cap meant to catch
        # an obvious typo (e.g. 200), not a considered upper bound on real policy.
        if not (0 <= max_study_gap_years <= 20):
            raise ValueError("max_study_gap_years must be between 0 and 20")


class UniversityCreate(BaseModel):
    master_university_id: str | None = Field(default=None, min_length=1, max_length=50)
    university_name: str = Field(min_length=1, max_length=255)
    min_ielts_required: float | None = None
    min_pte_required: int | None = None
    min_ielts_equivalent_required: int | None = None
    min_cgpa_required: float | None = None
    moi_allowed: bool | None = None
    ielts_equivalent_allowed: bool | None = None
    average_tuition_fee_annual_gbp: int | None = None
    average_living_cost_annual_gbp: int | None = None
    scholarship_available: bool | None = None
    max_study_gap_years: int | None = None
    available_intakes: list[str] | None = None
    available_degrees: list[str] | None = None
    country: str | None = Field(default=None, max_length=100)
    city: str | None = Field(default=None, max_length=100)
    data_source: Literal["scraped", "excel_import"] = "scraped"
    apply_url: str | None = None

    @model_validator(mode="after")
    def _validate_ranges(self) -> "UniversityCreate":
        _check_requirement_ranges(
            min_ielts_required=self.min_ielts_required,
            min_pte_required=self.min_pte_required,
            min_ielts_equivalent_required=self.min_ielts_equivalent_required,
            min_cgpa_required=self.min_cgpa_required,
            max_study_gap_years=self.max_study_gap_years,
        )
        return self


class UniversityRead(UniversityCreate):
    master_university_id: str = Field(min_length=1, max_length=50)
    last_updated: datetime

    @model_validator(mode="after")
    def _validate_ranges(self) -> "UniversityRead":
        # Overrides UniversityCreate._validate_ranges as a no-op. This model is also
        # built directly from existing DB rows (see university_detail._metadata_read), including
        # values written by the scrape/delta pipeline (app.services.metadata_delta),
        # which never range-checks these fields. Re-running the create/patch-time bound
        # check here would break reads of any already-persisted out-of-range row.
        return self


_REQUIREMENT_FIELDS = (
    "min_ielts_required",
    "min_pte_required",
    "min_ielts_equivalent_required",
    "min_cgpa_required",
    "max_study_gap_years",
    "moi_allowed",
    "ielts_equivalent_allowed",
    "scholarship_available",
    "average_tuition_fee_annual_gbp",
    "average_living_cost_annual_gbp",
    "available_intakes",
    "available_degrees",
    "apply_url",
)

# TEXT[] columns need an explicit CAST when bound as a query parameter --
# asyncpg can't infer the array element type from a bare (possibly NULL)
# Python list/None parameter otherwise. Every other array-column write in
# this codebase follows the same convention (_INSERT_UNIVERSITY below,
# app/services/alumni.py, app/services/student_submissions.py).
_ARRAY_REQUIREMENT_FIELDS = frozenset({"available_intakes", "available_degrees"})


class UniversityRequirementsPatch(BaseModel):
    """Manual admin correction of university_metadata's requirement/cost/array
    fields. 10 of these (everything except available_intakes/available_degrees/
    apply_url) the scrape/delta pipeline can also confirm; those 3 are
    manual-only -- app.services.metadata_delta.ExtractedUniversityMetadata
    deliberately doesn't extract them (available_intakes/available_degrees:
    see migration f8c30b6a1e92; apply_url: not derivable from scraped
    content). A field omitted from the request is left untouched; a field
    explicitly sent as null clears it back to "not yet verified" -- the two
    are distinguished via model_dump(exclude_unset=True) in
    update_requirements, not by the Optional type alone (every field
    defaults to None either way).
    """

    min_ielts_required: float | None = None
    min_pte_required: int | None = None
    min_ielts_equivalent_required: int | None = None
    min_cgpa_required: float | None = None
    max_study_gap_years: int | None = None
    moi_allowed: bool | None = None
    ielts_equivalent_allowed: bool | None = None
    scholarship_available: bool | None = None
    average_tuition_fee_annual_gbp: int | None = None
    average_living_cost_annual_gbp: int | None = None
    available_intakes: list[str] | None = None
    available_degrees: list[str] | None = None
    apply_url: str | None = None

    @model_validator(mode="after")
    def _validate_ranges(self) -> "UniversityRequirementsPatch":
        _check_requirement_ranges(
            min_ielts_required=self.min_ielts_required,
            min_pte_required=self.min_pte_required,
            min_ielts_equivalent_required=self.min_ielts_equivalent_required,
            min_cgpa_required=self.min_cgpa_required,
            max_study_gap_years=self.max_study_gap_years,
        )
        return self


_INSERT_UNIVERSITY = text("""
    INSERT INTO university_metadata (
        master_university_id, university_name,
        min_ielts_required, min_pte_required, min_ielts_equivalent_required,
        min_cgpa_required, moi_allowed, ielts_equivalent_allowed,
        average_tuition_fee_annual_gbp, average_living_cost_annual_gbp,
        scholarship_available, max_study_gap_years,
        available_intakes, available_degrees, country, city, data_source, apply_url
    ) VALUES (
        :master_university_id, :university_name,
        :min_ielts_required, :min_pte_required, :min_ielts_equivalent_required,
        :min_cgpa_required, :moi_allowed, :ielts_equivalent_allowed,
        :average_tuition_fee_annual_gbp, :average_living_cost_annual_gbp,
        :scholarship_available, :max_study_gap_years,
        CAST(:available_intakes AS TEXT[]), CAST(:available_degrees AS TEXT[]), :country,
        :city, :data_source, :apply_url
    )
    RETURNING last_updated
    """)

_SELECT_UNIVERSITY_EXISTS = text(
    "SELECT 1 FROM university_metadata WHERE master_university_id = :master_university_id"
)


async def create_university(engine: AsyncEngine, payload: UniversityCreate) -> UniversityRead:
    university_id = payload.master_university_id or f"uni-{uuid4().hex[:12]}"
    country = validate_country_name(payload.country) if payload.country else None
    params = payload.model_dump() | {"master_university_id": university_id, "country": country}
    try:
        async with engine.begin() as conn:
            row = (await conn.execute(_INSERT_UNIVERSITY, params)).one()
    except IntegrityError as exc:
        raise UniversityAlreadyExistsError(university_id) from exc
    return UniversityRead(**params | {"last_updated": row.last_updated})


async def university_exists(engine: AsyncEngine, master_university_id: str) -> bool:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                _SELECT_UNIVERSITY_EXISTS, {"master_university_id": master_university_id}
            )
        ).first()
    return row is not None


_SELECT_REQUIREMENTS_FOR_UPDATE = text(
    f"SELECT {', '.join(_REQUIREMENT_FIELDS)} FROM university_metadata "
    "WHERE master_university_id = :master_university_id"
)

_SELECT_FULL_METADATA_ROW = text(
    "SELECT * FROM university_metadata WHERE master_university_id = :master_university_id"
)

# Direct write, not routed through the staging/cutover pipeline -- there's no
# content-atomicity concern for a single field the way there is for chunk batches.
# One audit row PER touched field (university_metadata_staging is per-field
# since migration c4d8f26b91a3), each already-applied at insert time, so a
# manually-confirmed field satisfies the exact same "has an applied field"
# provenance check as a scrape-confirmed one -- a human directly correcting a
# value is a legitimate confirmation source, just not an automated one.
_INSERT_MANUAL_EDIT_AUDIT = text("""
    INSERT INTO university_metadata_staging
        (master_university_id, field_name, proposed_changes, model_used, applied_at)
    VALUES (
        :master_university_id, :field_name, CAST(:proposed_changes AS JSONB),
        'manual admin edit', CURRENT_TIMESTAMP
    )
    """)

# a human just decided a field directly -- any AI proposal still awaiting
# review for that same field is now moot and shouldn't linger (same pattern
# as metadata_delta.store_staged_delta's supersede-on-new-proposal)
_SUPERSEDE_PENDING_FIELDS = text("""
    UPDATE university_metadata_staging SET superseded_at = CURRENT_TIMESTAMP
    WHERE master_university_id = :master_university_id
      AND field_name = ANY(:field_names)
      AND applied_at IS NULL AND superseded_at IS NULL
    """)


async def update_requirements(
    engine: AsyncEngine, redis: Redis, master_university_id: str, patch: UniversityRequirementsPatch
) -> UniversityRead:
    """redis: this is a direct write to live university_metadata (see the
    module comment above this function) -- Sprint 8 Part A's search cache
    must be invalidated for this university once the write below commits."""
    fields: dict[str, Any] = patch.model_dump(exclude_unset=True)
    async with engine.begin() as conn:
        current_row = (
            (
                await conn.execute(
                    _SELECT_REQUIREMENTS_FOR_UPDATE, {"master_university_id": master_university_id}
                )
            )
            .mappings()
            .first()
        )
        if current_row is None:
            raise UniversityNotFoundError(master_university_id)

        if fields:
            assignments = ", ".join(
                (
                    f"{field} = CAST(:{field} AS TEXT[])"
                    if field in _ARRAY_REQUIREMENT_FIELDS
                    else f"{field} = :{field}"
                )
                for field in fields
            )
            await conn.execute(
                text(
                    f"UPDATE university_metadata SET {assignments}, "
                    "last_updated = CURRENT_TIMESTAMP "
                    "WHERE master_university_id = :master_university_id"
                ),
                fields | {"master_university_id": master_university_id},
            )
            await conn.execute(
                _SUPERSEDE_PENDING_FIELDS,
                {"master_university_id": master_university_id, "field_names": sorted(fields)},
            )
            for field, value in fields.items():
                await conn.execute(
                    _INSERT_MANUAL_EDIT_AUDIT,
                    {
                        "master_university_id": master_university_id,
                        "field_name": field,
                        "proposed_changes": json.dumps(
                            {"current": current_row[field], "proposed": value}
                        ),
                    },
                )

        row = (
            (
                await conn.execute(
                    _SELECT_FULL_METADATA_ROW, {"master_university_id": master_university_id}
                )
            )
            .mappings()
            .one()
        )
    await search_cache.invalidate_university(redis, master_university_id)
    return UniversityRead(**dict(row))
