from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.core.admin_auth import AdminUser, require_permission
from app.services import activity as activity_service
from app.services import pipeline_agent_log
from app.services import universities as universities_service
from app.worker import run_pipeline_agent_task

router = APIRouter(prefix="/pipeline-agent", tags=["pipeline-agent"])

_read = Depends(require_permission("pipeline_agent:read"))


class RunPipelineAgentRequest(BaseModel):
    university_ids: list[str] = Field(min_length=1)


class PipelineAgentEnqueueResponse(BaseModel):
    run_id: str
    task_id: str


@router.post(
    "/run",
    response_model=PipelineAgentEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_pipeline_agent(
    request: Request,
    payload: RunPipelineAgentRequest,
    user: AdminUser = Depends(require_permission("pipeline_agent:write")),
) -> PipelineAgentEnqueueResponse:
    """Enqueue a fully autonomous, zero-human-checkpoint run of the whole
    CRM-sync -> mapping -> missing-field research -> scrape -> cutover ->
    cleanup pipeline for the given universities (app.services.
    pipeline_agent). No lock is taken here -- unlike the scrape/cutover
    enqueue routes, this task acquires each university's own locks itself,
    one at a time, as it reaches it."""
    engine = request.app.state.clients.engine
    for university_id in payload.university_ids:
        if not await universities_service.university_exists(engine, university_id):
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, f"university {university_id!r} does not exist"
            )

    run_id = f"pa-{uuid4().hex[:12]}"
    task_id = uuid4().hex
    run_pipeline_agent_task.apply_async(
        args=[run_id, payload.university_ids, user.user_id], task_id=task_id
    )
    await activity_service.log_action(
        engine,
        user.user_id,
        "pipeline_agent_run_started",
        entity_type="pipeline_agent_run",
        entity_id=run_id,
        detail=f"{len(payload.university_ids)} university(ies)",
    )
    return PipelineAgentEnqueueResponse(run_id=run_id, task_id=task_id)


@router.get("/runs", response_model=list[pipeline_agent_log.RunSummary], dependencies=[_read])
async def list_pipeline_agent_runs(
    request: Request, limit: int = 50
) -> list[pipeline_agent_log.RunSummary]:
    return await pipeline_agent_log.list_runs(request.app.state.clients.engine, limit=limit)


@router.get("/runs/{run_id}", response_model=pipeline_agent_log.RunDetail, dependencies=[_read])
async def get_pipeline_agent_run(request: Request, run_id: str) -> pipeline_agent_log.RunDetail:
    try:
        return await pipeline_agent_log.get_run_detail(request.app.state.clients.engine, run_id)
    except pipeline_agent_log.RunNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
