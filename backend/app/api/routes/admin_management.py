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
from app.services import admin_roles as roles_service
from app.services import admin_users as service
from app.services import email as email_service
from app.services import password_reset as password_reset_service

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


class ResetPasswordTriggerResponse(BaseModel):
    sent: bool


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


@router.post("/users/{user_id}/reset-password", response_model=ResetPasswordTriggerResponse)
async def trigger_password_reset(request: Request, user_id: str) -> ResetPasswordTriggerResponse:
    """The reset icon next to a user in /settings/user-management -- an
    authenticated admin acting on someone else, distinct from the public,
    unauthenticated /admin-auth/reset-password below that the EMAILED LINK
    itself hits. Generates a real token (app.services.password_reset) and
    emails a real reset link to that user's real, on-file email
    (app.services.email.send_password_reset_email, the same EmailJS/Resend/
    log chain the widget's OTP already uses). Never reveals a delivery
    failure here -- send_password_reset_email already degrades silently
    (logged, never raised); a blank Redis-down token additionally skips the
    send outright rather than emailing a link that could never validate."""
    clients = request.app.state.clients
    user = await service.get_user(clients.engine, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown user: {user_id}")
    token = await password_reset_service.create_reset_token(clients.redis, user.user_id, user.email)
    if token is not None:
        settings = request.app.state.settings
        reset_url = f"{settings.admin_panel_base_url}/reset-password?token={token}"
        await email_service.send_password_reset_email(settings, user.email, reset_url)
    return ResetPasswordTriggerResponse(sent=token is not None)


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
