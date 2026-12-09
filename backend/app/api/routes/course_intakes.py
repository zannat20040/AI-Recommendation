"""Admin API for the cross-university "Intakes" page: pick an intake period and
update every university that has an active intake in it, with one click."""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.core.admin_auth import AdminUser, require_permission
from app.services import intake_overview, intake_review, refresh_engine, worker_status
from app.services.refresh_engine import NothingToRefreshError, RunAlreadyActiveError

router = APIRouter(prefix="/course-intakes", tags=["course-intakes"])

_read = Depends(require_permission("course_entries:read"))
_write_user = Depends(require_permission("course_entries:write"))


class PeriodRequest(BaseModel):
    month: int = Field(ge=1, le=12)
    year: int = Field(ge=2000, le=2100)


class UniversityStart(BaseModel):
    master_university_id: str
    university_name: str
    outcome: str  # started | already_running | nothing_to_refresh
    run_id: int | None = None
    detail: str | None = None


def _enqueue(run_id: int) -> None:
    from app.worker import run_course_refresh

    run_course_refresh.delay(run_id)


@router.get("", response_model=list[intake_overview.IntakePeriod], dependencies=[_read])
async def list_periods(request: Request) -> list[intake_overview.IntakePeriod]:
    return await intake_overview.list_periods(request.app.state.clients.engine)


@router.get("/worker", response_model=worker_status.WorkerStatus, dependencies=[_read])
async def worker(request: Request) -> worker_status.WorkerStatus:
    """What the server's one worker is doing and what waits behind it."""
    clients = request.app.state.clients
    return await worker_status.worker_status(clients.engine, clients.redis)


@router.get(
    "/status", response_model=list[intake_overview.UniversityRunStatus], dependencies=[_read]
)
async def period_status(
    request: Request, month: int, year: int
) -> list[intake_overview.UniversityRunStatus]:
    return await intake_overview.period_status(request.app.state.clients.engine, month, year)


@router.get("/review", response_model=list[intake_review.UniversityReview], dependencies=[_read])
async def period_review(
    request: Request, month: int, year: int
) -> list[intake_review.UniversityReview]:
    """What to check by hand before publishing this period. Read only."""
    return await intake_review.review(request.app.state.clients.engine, month, year)


@router.post("/refresh", response_model=list[UniversityStart])
async def refresh_period(
    request: Request, payload: PeriodRequest, user: AdminUser = _write_user
) -> list[UniversityStart]:
    """One click: an auto run for every university with an active intake in that
    month+year. It looks for new pages, re-reads known ones and stages the result;
    nothing goes live. A university already running is reported, never doubled up."""
    engine = request.app.state.clients.engine
    results: list[UniversityStart] = []
    for uid, name, _count in await intake_overview.universities_for_period(
        engine, payload.month, payload.year
    ):
        entry = UniversityStart(master_university_id=uid, university_name=name, outcome="started")
        try:
            run = await refresh_engine.create_run(
                engine,
                uid,
                mode="ingest",
                auto=True,
                month=payload.month,
                year=payload.year,
                created_by=user.user_id,
            )
            entry.run_id = run.id
            _enqueue(run.id)
        except RunAlreadyActiveError as exc:
            entry.outcome, entry.detail = "already_running", str(exc)
        except NothingToRefreshError as exc:
            entry.outcome, entry.detail = "nothing_to_refresh", str(exc)
        results.append(entry)
    if not results:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no active intake for that month and year")
    return results
