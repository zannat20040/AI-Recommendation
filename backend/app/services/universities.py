from datetime import datetime
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine


class UniversityAlreadyExistsError(Exception):
    def __init__(self, master_university_id: str) -> None:
        super().__init__(f"university {master_university_id!r} already exists")
        self.master_university_id = master_university_id


class UniversityNotFoundError(Exception):
    def __init__(self, master_university_id: str) -> None:
        super().__init__(f"university {master_university_id!r} does not exist")
        self.master_university_id = master_university_id


class UniversityCreate(BaseModel):
    master_university_id: str | None = Field(default=None, min_length=1, max_length=50)
    university_name: str = Field(min_length=1, max_length=255)
    min_ielts_required: float = 99.0
    min_pte_required: int = 99
    min_ielts_equivalent_required: int = 99
    min_cgpa_required: float = 4.0
    moi_allowed: bool = False
    ielts_equivalent_allowed: bool = False
    average_tuition_fee_annual_gbp: int | None = None
    average_living_cost_annual_gbp: int | None = None
    scholarship_available: bool = False
    max_study_gap_years: int = 0
    available_intakes: list[str] = Field(default_factory=list)
    available_degrees: list[str] = Field(default_factory=list)
    country: str | None = Field(default=None, max_length=100)


class UniversityRead(UniversityCreate):
    master_university_id: str = Field(min_length=1, max_length=50)
    last_updated: datetime


_INSERT_UNIVERSITY = text("""
    INSERT INTO university_metadata (
        master_university_id, university_name,
        min_ielts_required, min_pte_required, min_ielts_equivalent_required,
        min_cgpa_required, moi_allowed, ielts_equivalent_allowed,
        average_tuition_fee_annual_gbp, average_living_cost_annual_gbp,
        scholarship_available, max_study_gap_years,
        available_intakes, available_degrees, country
    ) VALUES (
        :master_university_id, :university_name,
        :min_ielts_required, :min_pte_required, :min_ielts_equivalent_required,
        :min_cgpa_required, :moi_allowed, :ielts_equivalent_allowed,
        :average_tuition_fee_annual_gbp, :average_living_cost_annual_gbp,
        :scholarship_available, :max_study_gap_years,
        CAST(:available_intakes AS TEXT[]), CAST(:available_degrees AS TEXT[]), :country
    )
    RETURNING last_updated
    """)

_SELECT_UNIVERSITY_EXISTS = text(
    "SELECT 1 FROM university_metadata WHERE master_university_id = :master_university_id"
)


async def create_university(engine: AsyncEngine, payload: UniversityCreate) -> UniversityRead:
    university_id = payload.master_university_id or f"uni-{uuid4().hex[:12]}"
    params = payload.model_dump() | {"master_university_id": university_id}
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
