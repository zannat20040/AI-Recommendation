from fastapi import APIRouter, Depends, Request

from app.core.admin_auth import AdminUser, get_current_admin_user
from app.services.sidebar_counts import SidebarCounts, get_sidebar_counts

router = APIRouter(prefix="/admin", tags=["sidebar"])


@router.get("/sidebar-counts", response_model=SidebarCounts)
async def sidebar_counts(
    request: Request, user: AdminUser = Depends(get_current_admin_user)
) -> SidebarCounts:
    """Menu badge numbers for the logged-in user, instead of downloading every list."""
    return await get_sidebar_counts(request.app.state.clients.engine, user.role_id)
