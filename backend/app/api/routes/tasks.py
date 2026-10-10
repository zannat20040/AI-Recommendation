"""Generic Celery task-status lookup -- not Scrape/Cutover-specific, reusable
for any future async admin action. Reports Celery's own execution state
honestly; it has no knowledge of what a given task's result payload MEANS
(e.g. cutover's own `success: false` for "nothing_staged" is still a Celery
SUCCESS -- the caller must inspect the result payload's own fields to judge
real business outcome, this endpoint only tells you whether the task
function raised or not).
"""

import asyncio
from typing import Any, Literal

from celery.result import AsyncResult
from fastapi import APIRouter
from pydantic import BaseModel

from app.worker import celery_app

router = APIRouter(prefix="/tasks", tags=["tasks"])


class TaskStatusResponse(BaseModel):
    task_id: str
    status: Literal["pending", "running", "success", "failure"]
    celery_state: str  # raw Celery state (PENDING/STARTED/SUCCESS/...), for debugging
    result: Any | None = None  # the task's return value -- only set when status == "success"
    error: str | None = None  # stringified failure reason -- only set when status == "failure"
    # Only set when celery_state == "PROGRESS" (a task that calls its own
    # self.update_state(state="PROGRESS", meta={...}) mid-run, e.g.
    # run_embedding_migration_task) -- whatever shape that task's own meta
    # dict has; this endpoint has no opinion on it, same as `result` above.
    progress: dict[str, Any] | None = None


# Celery states this project's tasks can reach: PENDING (queued, not started --
# indistinguishable from "task_id was never enqueued", an inherent AsyncResult
# limitation, not fixable here), STARTED (task_track_started=True makes this
# durable), RETRY, SUCCESS, FAILURE, REVOKED. Anything unrecognized maps to
# "running" rather than "success" -- never silently claim success.
_STATE_MAP: dict[str, Literal["pending", "running", "success", "failure"]] = {
    "PENDING": "pending",
    "STARTED": "running",
    "RETRY": "running",
    "SUCCESS": "success",
    "FAILURE": "failure",
    "REVOKED": "failure",
}


def _fetch_task_status_sync(task_id: str) -> TaskStatusResponse:
    # AsyncResult does synchronous Redis I/O -- called via asyncio.to_thread
    # below, same pattern as worker.task_is_alive's callers.
    async_result = AsyncResult(task_id, app=celery_app)
    celery_state = async_result.state
    status = _STATE_MAP.get(celery_state, "running")
    result = async_result.result if status == "success" else None
    error = None
    if status == "failure":
        error = str(async_result.result) or f"task {celery_state.lower()}"
    progress = async_result.info if celery_state == "PROGRESS" else None
    return TaskStatusResponse(
        task_id=task_id,
        status=status,
        celery_state=celery_state,
        result=result,
        error=error,
        progress=progress if isinstance(progress, dict) else None,
    )


@router.get("/{task_id}", response_model=TaskStatusResponse)
async def get_task_status(task_id: str) -> TaskStatusResponse:
    return await asyncio.to_thread(_fetch_task_status_sync, task_id)
