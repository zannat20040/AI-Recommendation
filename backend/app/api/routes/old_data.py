from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app.api.routes.universities import _acquire_both_locks_or_409, _release_both_locks
from app.core.admin_auth import AdminUser, require_permission
from app.services import activity as activity_service
from app.services import old_data
from app.services import universities as universities_service
from app.worker import delete_old_data as delete_old_data_task

router = APIRouter(prefix="/universities", tags=["old-data"])


class OldDataDeleteRequest(BaseModel):
    confirm_name: str
    include_requirements: bool = False


class OldDataEnqueueResponse(BaseModel):
    task_id: str
    master_university_id: str


@router.get(
    "/{university_id}/old-data",
    response_model=old_data.OldDataPreview,
    dependencies=[Depends(require_permission("universities:read"))],
)
async def preview_old_data(request: Request, university_id: str) -> old_data.OldDataPreview:
    try:
        return await old_data.preview(request.app.state.clients.engine, university_id)
    except universities_service.UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post(
    "/{university_id}/old-data/delete",
    response_model=OldDataEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def delete_old_data(
    request: Request,
    university_id: str,
    payload: OldDataDeleteRequest,
    user: AdminUser = Depends(require_permission("universities:write")),
) -> OldDataEnqueueResponse:
    """Hard delete of the data from before the intake system; the university stays.
    The caller has to send the university's exact name."""
    engine = request.app.state.clients.engine
    name = await universities_service.get_university_name(engine, university_id)
    if name is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"university {university_id!r} does not exist"
        )
    if payload.confirm_name.strip() != name.strip():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "the typed name does not match this university"
        )
    task_id = uuid4().hex
    await _acquire_both_locks_or_409(request, university_id, task_id, "delete old data")
    try:
        delete_old_data_task.apply_async(
            args=[university_id, payload.include_requirements], task_id=task_id
        )
    except Exception:
        await _release_both_locks(request, university_id, task_id)
        raise
    await activity_service.log_action(
        engine,
        user.user_id,
        "old_data_delete_started",
        entity_type="university",
        entity_id=university_id,
    )
    return OldDataEnqueueResponse(task_id=task_id, master_university_id=university_id)
