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

from app.core.admin_auth import create_session, delete_session
from app.services import admin_users as service
from app.services.rate_limit import rate_limiter

router = APIRouter(prefix="/admin-auth", tags=["admin-auth"])

# Named module-level object (not an inline Depends(rate_limiter(...)) closure)
# so tests can target it via app.dependency_overrides, same convention
# matching.py's matching_search_rate_limit already established.
ADMIN_LOGIN_LIMIT = 10
ADMIN_LOGIN_WINDOW_SECONDS = 10 * 60
admin_login_rate_limit = rate_limiter("admin_login", ADMIN_LOGIN_LIMIT, ADMIN_LOGIN_WINDOW_SECONDS)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class LoginResponse(BaseModel):
    session_token: str
    email: str
    role_id: str


class LogoutRequest(BaseModel):
    session_token: str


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
