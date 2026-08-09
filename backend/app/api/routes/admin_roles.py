"""CRUD for admin_roles / admin_role_permissions -- how an Admin-role user
creates/edits roles and assigns which permissions each one has, via the
admin UI itself (never manual DB edits). User CRUD lives in
admin_management.py; both routers share the same '/admin-management'
prefix and 'admin:manage_users' permission gate, registered as separate
FastAPI routers (app.main includes both).
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app.core.admin_auth import require_permission
from app.services import admin_roles as roles_service

router = APIRouter(
    prefix="/admin-management",
    tags=["admin-management"],
    dependencies=[Depends(require_permission("admin:manage_users"))],
)


class AdminRoleResponse(BaseModel):
    role_id: str
    display_name: str
    permission_keys: list[str]


class CreateRoleRequest(BaseModel):
    role_id: str
    display_name: str


class SetRolePermissionsRequest(BaseModel):
    permission_keys: list[str]


@router.get("/roles", response_model=list[AdminRoleResponse])
async def list_roles(request: Request) -> list[AdminRoleResponse]:
    roles = await roles_service.list_roles(request.app.state.clients.engine)
    return [AdminRoleResponse(**r.__dict__) for r in roles]


@router.post("/roles", response_model=AdminRoleResponse, status_code=status.HTTP_201_CREATED)
async def create_role(request: Request, payload: CreateRoleRequest) -> AdminRoleResponse:
    try:
        role = await roles_service.create_role(
            request.app.state.clients.engine, payload.role_id, payload.display_name
        )
    except roles_service.RoleAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"role already exists: {exc}") from exc
    return AdminRoleResponse(**role.__dict__)


@router.delete("/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(request: Request, role_id: str) -> None:
    """Blocked with 409 while any real admin_users row still has this role
    -- see admin_roles.delete_role's own docstring for why that check has
    to happen before the DELETE, not after."""
    try:
        await roles_service.delete_role(request.app.state.clients.engine, role_id)
    except roles_service.RoleNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown role: {exc}") from exc
    except roles_service.RoleInUseError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.patch("/roles/{role_id}/permissions", response_model=AdminRoleResponse)
async def set_role_permissions(
    request: Request, role_id: str, payload: SetRolePermissionsRequest
) -> AdminRoleResponse:
    try:
        role = await roles_service.set_role_permissions(
            request.app.state.clients.engine, role_id, payload.permission_keys
        )
    except roles_service.InvalidPermissionKeyError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"unknown permission key(s): {exc}"
        ) from exc
    except roles_service.RoleNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown role: {exc}") from exc
    return AdminRoleResponse(**role.__dict__)


@router.get("/permissions", response_model=list[str])
async def list_all_permissions() -> list[str]:
    return roles_service.ALL_PERMISSION_KEYS
