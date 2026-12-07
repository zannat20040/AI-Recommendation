"""CRUD for admin_users -- how an Admin-role user creates staff accounts and
assigns roles, via the admin UI itself (never manual DB edits). Every route
here requires the 'admin:manage_users' permission -- itself just another
row in admin_role_permissions, not a hardcoded role check, so a future role
could also be granted it. Role/permission CRUD lives in admin_roles.py, a
separate router sharing this same prefix and permission gate (app.main
includes both).
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, EmailStr

from app.core.admin_auth import AdminUser, require_permission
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


class AdminUserPageResponse(BaseModel):
    items: list[AdminUserResponse]
    total: int
    page: int
    page_size: int
    counts_by_role: dict[str, int]
    active: int
    suspended: int


class CreateUserRequest(BaseModel):
    email: EmailStr
    password: str
    role_id: str


class UpdateUserRequest(BaseModel):
    role_id: str
    is_active: bool


class ResetPasswordTriggerResponse(BaseModel):
    sent: bool


@router.get("/users", response_model=list[AdminUserResponse])
async def list_users(request: Request) -> list[AdminUserResponse]:
    users = await service.list_users(request.app.state.clients.engine)
    return [AdminUserResponse(**u.__dict__) for u in users]


# must stay declared before any "/users/{user_id}" route
@router.get("/users/page", response_model=AdminUserPageResponse)
async def list_users_page(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    role: str | None = Query(None, max_length=100),
    search: str = Query("", max_length=200),
) -> AdminUserPageResponse:
    """One page of staff accounts, oldest first -- role tab and search applied
    in SQL, with true per-role tab counts."""
    result = await service.list_users_page(
        request.app.state.clients.engine,
        page=page,
        page_size=page_size,
        role=role,
        search=search,
    )
    return AdminUserPageResponse(
        items=[AdminUserResponse(**u.__dict__) for u in result.items],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        counts_by_role=result.counts_by_role,
        active=result.active,
        suspended=result.suspended,
    )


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


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    request: Request,
    user_id: str,
    user: AdminUser = Depends(require_permission("admin:manage_users")),
) -> None:
    """The "Remove account" trash icon on /settings/user-management -- was
    present in the UI with no handler wired up at all and no backend route
    (confirmed real gap, 2026-10: Suspend/Activate always worked via
    update_user, Delete never did anything). Self-delete (deleting the
    account you're currently acting as) is rejected here, before the
    service even runs, since that's a real, easy-to-hit accidental-lockout
    mistake a confirm dialog alone doesn't fully guard against."""
    if user_id == user.user_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "you can't delete the account you're currently logged in as"
        )
    try:
        await service.delete_user(request.app.state.clients.engine, user_id)
    except service.UserNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown user: {exc}") from exc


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
