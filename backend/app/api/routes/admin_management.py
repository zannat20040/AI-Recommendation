"""CRUD for admin_users / admin_roles / admin_role_permissions -- how an
Admin-role user creates staff accounts, assigns roles, and edits which
permissions a role has, all via the admin UI itself (never manual DB edits).
Every route here requires the 'admin:manage_users' permission -- itself
just another row in admin_role_permissions, not a hardcoded role check, so
a future role could also be granted it.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr

from app.core.admin_auth import require_permission
from app.services import admin_users as service

router = APIRouter(
    prefix="/admin-management",
    tags=["admin-management"],
    dependencies=[Depends(require_permission("admin:manage_users"))],
)


class AdminUserResponse(BaseModel):
    user_id: str
    email: str
    role_id: str
    is_active: bool


class CreateUserRequest(BaseModel):
    email: EmailStr
    password: str
    role_id: str


class UpdateUserRequest(BaseModel):
    role_id: str
    is_active: bool


class AdminRoleResponse(BaseModel):
    role_id: str
    display_name: str
    permission_keys: list[str]


class CreateRoleRequest(BaseModel):
    role_id: str
    display_name: str


class SetRolePermissionsRequest(BaseModel):
    permission_keys: list[str]


@router.get("/users", response_model=list[AdminUserResponse])
async def list_users(request: Request) -> list[AdminUserResponse]:
    users = await service.list_users(request.app.state.clients.engine)
    return [AdminUserResponse(**u.__dict__) for u in users]


@router.post("/users", response_model=AdminUserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(request: Request, payload: CreateUserRequest) -> AdminUserResponse:
    try:
        user = await service.create_user(
            request.app.state.clients.engine, payload.email, payload.password, payload.role_id
        )
    except service.WeakPasswordError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except service.EmailAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"email already in use: {exc}") from exc
    except service.RoleNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown role: {exc}") from exc
    return AdminUserResponse(**user.__dict__)


@router.patch("/users/{user_id}", response_model=AdminUserResponse)
async def update_user(
    request: Request, user_id: str, payload: UpdateUserRequest
) -> AdminUserResponse:
    try:
        user = await service.update_user(
            request.app.state.clients.engine,
            user_id,
            role_id=payload.role_id,
            is_active=payload.is_active,
        )
    except service.RoleNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown role: {exc}") from exc
    except service.UserNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown user: {exc}") from exc
    return AdminUserResponse(**user.__dict__)


@router.get("/roles", response_model=list[AdminRoleResponse])
async def list_roles(request: Request) -> list[AdminRoleResponse]:
    roles = await service.list_roles(request.app.state.clients.engine)
    return [AdminRoleResponse(**r.__dict__) for r in roles]


@router.post("/roles", response_model=AdminRoleResponse, status_code=status.HTTP_201_CREATED)
async def create_role(request: Request, payload: CreateRoleRequest) -> AdminRoleResponse:
    try:
        role = await service.create_role(
            request.app.state.clients.engine, payload.role_id, payload.display_name
        )
    except service.RoleAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"role already exists: {exc}") from exc
    return AdminRoleResponse(**role.__dict__)


@router.delete("/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(request: Request, role_id: str) -> None:
    """Blocked with 409 while any real admin_users row still has this role
    -- see admin_users.delete_role's own docstring for why that check has
    to happen before the DELETE, not after."""
    try:
        await service.delete_role(request.app.state.clients.engine, role_id)
    except service.RoleNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown role: {exc}") from exc
    except service.RoleInUseError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.patch("/roles/{role_id}/permissions", response_model=AdminRoleResponse)
async def set_role_permissions(
    request: Request, role_id: str, payload: SetRolePermissionsRequest
) -> AdminRoleResponse:
    try:
        role = await service.set_role_permissions(
            request.app.state.clients.engine, role_id, payload.permission_keys
        )
    except service.InvalidPermissionKeyError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"unknown permission key(s): {exc}"
        ) from exc
    except service.RoleNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown role: {exc}") from exc
    return AdminRoleResponse(**role.__dict__)


@router.get("/permissions", response_model=list[str])
async def list_all_permissions() -> list[str]:
    return service.ALL_PERMISSION_KEYS
