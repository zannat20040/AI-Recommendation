import logging
from datetime import date

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel

from app.core.admin_auth import AdminUser, get_current_admin_user, require_permission
from app.services import activity as activity_service
from app.services.activity import ActionLogEntry, DailySummary, LiveUser

# Reporting your OWN presence (heartbeat) needs no special permission --
# every logged-in admin may do this, same as every other authenticated
# route implicitly "reports" activity just by being called. VIEWING
# everyone else's activity is the sensitive part, gated by activity:read
# (see migration fe1a42d9531f -- 'admin' role only by default).
router = APIRouter(prefix="/admin/activity", tags=["activity"])
logger = logging.getLogger(__name__)

_read = Depends(require_permission("activity:read"))


class HeartbeatRequest(BaseModel):
    path: str


@router.post("/heartbeat", status_code=status.HTTP_204_NO_CONTENT)
async def heartbeat(
    request: Request,
    payload: HeartbeatRequest,
    user: AdminUser = Depends(get_current_admin_user),
) -> None:
    """Fire-and-forget from the client's perspective -- a Redis/DB hiccup
    here must never surface as a browser-visible error for someone just
    using the app, so any failure is logged and swallowed, not raised."""
    try:
        clients = request.app.state.clients
        await activity_service.record_heartbeat(
            clients.engine, clients.redis, user.user_id, payload.path[:255]
        )
    except Exception:
        logger.exception("heartbeat recording failed for user %s", user.user_id)


@router.get("/live", response_model=list[LiveUser], dependencies=[_read])
async def live_users(request: Request) -> list[LiveUser]:
    clients = request.app.state.clients
    return await activity_service.get_live_users(clients.engine, clients.redis)


@router.get("/daily", response_model=list[DailySummary], dependencies=[_read])
async def daily_summary(
    request: Request, activity_date: date = Query(default_factory=date.today, alias="date")
) -> list[DailySummary]:
    return await activity_service.get_daily_summary(request.app.state.clients.engine, activity_date)


@router.get("/daily/{user_id}/log", response_model=list[ActionLogEntry], dependencies=[_read])
async def user_action_log(
    request: Request,
    user_id: str,
    activity_date: date = Query(default_factory=date.today, alias="date"),
) -> list[ActionLogEntry]:
    return await activity_service.get_action_log(
        request.app.state.clients.engine, user_id, activity_date
    )
