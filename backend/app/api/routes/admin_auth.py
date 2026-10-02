"""Login/logout for the admin panel's own per-user RBAC system (see
app.core.admin_auth). Genuinely separate from CRM's shared-secret gate
(app.core.auth) -- these routes are the ONLY new public-from-Next.js surface
this feature adds; every other admin route stays behind require_permission.

Rate-limited (reusing app.services.rate_limit's existing module, same
Depends() pattern as /matching/search and /widget/submit-documents) --
a login endpoint is a classic brute-force target.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr

from app.core.admin_auth import (
    AdminUser,
    create_session,
    delete_session,
    get_current_admin_user,
    revoke_all_sessions,
)
from app.services import admin_roles as roles_service
from app.services import admin_users as service
from app.services import email as email_service
from app.services import password_reset as password_reset_service
from app.services.rate_limit import rate_limiter

router = APIRouter(prefix="/admin-auth", tags=["admin-auth"])

# Named module-level object (not an inline Depends(rate_limiter(...)) closure)
# so tests can target it via app.dependency_overrides, same convention
# matching.py's matching_search_rate_limit already established.
ADMIN_LOGIN_LIMIT = 10
ADMIN_LOGIN_WINDOW_SECONDS = 10 * 60
admin_login_rate_limit = rate_limiter("admin_login", ADMIN_LOGIN_LIMIT, ADMIN_LOGIN_WINDOW_SECONDS)

# /reset-password is hit by whoever holds the emailed link, unauthenticated,
# same brute-force-target reasoning as login above (a token-guessing script
# hammering this endpoint) -- same limit/window.
RESET_PASSWORD_LIMIT = 10
RESET_PASSWORD_WINDOW_SECONDS = 10 * 60
reset_password_rate_limit = rate_limiter(
    "reset_password", RESET_PASSWORD_LIMIT, RESET_PASSWORD_WINDOW_SECONDS
)

# /forgot-password is the public self-service entry point into the same
# reset flow /admin-management/users/{id}/reset-password already triggers
# -- unauthenticated and email-driven, so it's both a brute-force/spam
# target (someone hammering real inboxes with reset emails) and an email-
# enumeration target, hence a tighter limit than login's own.
FORGOT_PASSWORD_LIMIT = 5
FORGOT_PASSWORD_WINDOW_SECONDS = 10 * 60
forgot_password_rate_limit = rate_limiter(
    "forgot_password", FORGOT_PASSWORD_LIMIT, FORGOT_PASSWORD_WINDOW_SECONDS
)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class LoginResponse(BaseModel):
    session_token: str
    email: str
    role_id: str


class LogoutRequest(BaseModel):
    session_token: str


class MeResponse(BaseModel):
    email: str
    role_id: str
    permission_keys: list[str]


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class ResetPasswordResponse(BaseModel):
    ok: bool


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ForgotPasswordResponse(BaseModel):
    ok: bool = True


@router.post("/login", response_model=LoginResponse, dependencies=[Depends(admin_login_rate_limit)])
async def login(request: Request, payload: LoginRequest) -> LoginResponse:
    clients = request.app.state.clients
    user = await service.verify_login(clients.engine, payload.email, payload.password)
    if user is None:
        # Deliberately identical for "no such email" and "wrong password" --
        # see verify_login's own docstring.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid email or password")
    token = await create_session(clients.redis, user.user_id)
    return LoginResponse(session_token=token, email=user.email, role_id=user.role_id)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, payload: LogoutRequest) -> None:
    await delete_session(request.app.state.clients.redis, payload.session_token)


@router.get("/me", response_model=MeResponse)
async def me(request: Request, user: AdminUser = Depends(get_current_admin_user)) -> MeResponse:
    """Any logged-in user's own role + effective permissions -- gated only
    by being logged in (no specific permission_key), since this is what lets
    the frontend decide what to render at all, not something itself behind
    a permission check. Real enforcement is unchanged: still require_permission
    on every actual data route, this is a UX signal only (see RouteGuard.tsx)."""
    engine = request.app.state.clients.engine
    permission_keys = await roles_service.get_permissions_for_role(engine, user.role_id)
    return MeResponse(email=user.email, role_id=user.role_id, permission_keys=permission_keys)


@router.post(
    "/reset-password",
    response_model=ResetPasswordResponse,
    dependencies=[Depends(reset_password_rate_limit)],
)
async def reset_password(request: Request, payload: ResetPasswordRequest) -> ResetPasswordResponse:
    """Hit by whoever clicks the emailed link -- genuinely unauthenticated,
    no session yet (that's the whole point). consume_reset_token is the
    real security boundary: GETDEL makes it single-use atomically, and it
    never distinguishes invalid/expired/already-used (same "don't leak
    which" reasoning otp.py's own verify_code already documents), so every
    failure here reports the exact same generic 400. On success, revokes
    every session this user currently holds (app.core.admin_auth.
    revoke_all_sessions) -- a session created before this reset, e.g. one
    held by whoever actually needed the password changed, must not
    silently survive it."""
    clients = request.app.state.clients
    user_id = await password_reset_service.consume_reset_token(clients.redis, payload.token)
    if user_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This reset link is invalid or has expired. Please request a new one.",
        )
    try:
        await service.set_password(clients.engine, user_id, payload.new_password)
    except service.WeakPasswordError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except service.UserNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown user: {exc}") from exc
    await revoke_all_sessions(clients.redis, user_id)
    return ResetPasswordResponse(ok=True)


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    dependencies=[Depends(forgot_password_rate_limit)],
)
async def forgot_password(
    request: Request, payload: ForgotPasswordRequest
) -> ForgotPasswordResponse:
    """Public self-service entry point into the same reset-token+email flow
    /admin-management/users/{id}/reset-password already triggers for an
    already-logged-in admin acting on someone else -- this is the version
    for someone who isn't logged in anywhere at all. Always returns ok=True
    regardless of whether the email matches a real, active account -- same
    "never let the response reveal which emails exist" posture verify_login
    already documents; an attacker probing for valid admin emails must
    learn nothing from this response."""
    clients = request.app.state.clients
    user = await service.get_user_by_email(clients.engine, payload.email)
    if user is not None:
        token = await password_reset_service.create_reset_token(
            clients.redis, user.user_id, user.email
        )
        if token is not None:
            settings = request.app.state.settings
            reset_url = f"{settings.admin_panel_base_url}/reset-password?token={token}"
            await email_service.send_password_reset_email(settings, user.email, reset_url)
    return ForgotPasswordResponse()
