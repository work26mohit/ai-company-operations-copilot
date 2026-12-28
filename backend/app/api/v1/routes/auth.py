"""Authentication routes: registration, login, refresh rotation, and logout."""

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AuthorizationError
from app.core.security import generate_csrf_token
from app.db.session import get_db
from app.dependencies.auth import verify_csrf_for_cookie_auth, verify_csrf_if_cookie_present
from app.dependencies.security import enforce_public_rate_limit, enforce_user_rate_limit
from app.models.user import User
from app.schemas.auth import (
    AuthConfigResponse,
    AuthResponse,
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
)
from app.schemas.common import MessageResponse
from app.schemas.user import UserRead
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["authentication"])


def _set_auth_cookies(
    *,
    response: Response,
    refresh_token: str,
    settings: Settings,
) -> None:
    """Set HttpOnly refresh cookie and matching CSRF double-submit cookie."""
    max_age = settings.jwt_refresh_token_expire_days * 24 * 60 * 60
    csrf_token = generate_csrf_token()
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=refresh_token,
        max_age=max_age,
        httponly=True,
        secure=settings.is_cookie_secure,
        samesite=settings.cookie_samesite,
        path="/api/v1/auth",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        max_age=max_age,
        httponly=False,
        secure=settings.is_cookie_secure,
        samesite=settings.cookie_samesite,
        path="/",
    )


def _clear_auth_cookies(*, response: Response, settings: Settings) -> None:
    """Expire authentication and CSRF cookies on logout."""
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        path="/api/v1/auth",
        httponly=True,
        secure=settings.is_cookie_secure,
        samesite=settings.cookie_samesite,
    )
    response.delete_cookie(
        key=settings.csrf_cookie_name,
        path="/",
        httponly=False,
        secure=settings.is_cookie_secure,
        samesite=settings.cookie_samesite,
    )


@router.get(
    "/config",
    response_model=AuthConfigResponse,
    summary="Read public authentication policy flags",
)
async def get_auth_config(
    settings: Settings = Depends(get_settings),
) -> AuthConfigResponse:
    """Expose non-secret auth UI flags such as public registration availability."""
    return AuthConfigResponse(
        public_registration_enabled=settings.is_public_registration_allowed,
    )


@router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new employee user account",
    dependencies=[
        Depends(enforce_public_rate_limit("register", lambda s: s.rate_limit_register_per_window))
    ],
)
async def register(
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserRead:
    """Public registration always provisions a standard employee account when enabled."""
    if not settings.is_public_registration_allowed:
        raise AuthorizationError(
            "Public registration is disabled in this environment.",
            error_code="registration_disabled",
        )
    service = AuthService(db, settings)
    return await service.register_employee(payload)


@router.post(
    "/login",
    response_model=AuthResponse,
    summary="Authenticate user and issue access JWT + HttpOnly refresh cookie",
    dependencies=[
        Depends(enforce_public_rate_limit("login", lambda s: s.rate_limit_login_per_window))
    ],
)
async def login(
    payload: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthResponse:
    """Verify credentials and set session cookies."""
    service = AuthService(db, settings)
    auth_response, raw_refresh = await service.login(payload)
    _set_auth_cookies(response=response, refresh_token=raw_refresh, settings=settings)
    return auth_response


@router.post(
    "/refresh",
    response_model=AuthResponse,
    dependencies=[
        Depends(enforce_public_rate_limit("refresh", lambda s: s.rate_limit_refresh_per_window)),
        Depends(verify_csrf_for_cookie_auth),
    ],
    summary="Rotate refresh token cookie and issue a fresh access JWT",
)
async def refresh(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthResponse:
    """Validate CSRF + HttpOnly refresh cookie, rotate token, and return a new access token."""
    raw_refresh = request.cookies.get(settings.refresh_cookie_name)
    service = AuthService(db, settings)
    auth_response, new_raw_refresh = await service.refresh_session(
        raw_refresh,
        is_disconnected=request.is_disconnected,
    )
    _set_auth_cookies(response=response, refresh_token=new_raw_refresh, settings=settings)
    return auth_response


@router.post(
    "/logout",
    response_model=MessageResponse,
    dependencies=[Depends(verify_csrf_for_cookie_auth)],
    summary="Revoke refresh token and clear session cookies",
)
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> MessageResponse:
    """Invalidate refresh session in PostgreSQL and clear browser cookies."""
    raw_refresh = request.cookies.get(settings.refresh_cookie_name)
    service = AuthService(db, settings)
    await service.logout(raw_refresh)
    _clear_auth_cookies(response=response, settings=settings)
    return MessageResponse(message="Logged out successfully")


@router.post(
    "/change-password",
    response_model=MessageResponse,
    dependencies=[Depends(verify_csrf_if_cookie_present)],
    summary="Change authenticated user's password and revoke all existing sessions",
)
async def change_password(
    payload: ChangePasswordRequest,
    response: Response,
    current_user: User = Depends(
        enforce_user_rate_limit(
            "change_password",
            lambda s: s.rate_limit_change_password_per_window,
            allow_must_change_password=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> MessageResponse:
    """Update authenticated user's password atomically, invalidate tokens, and clear cookies."""
    service = AuthService(db, settings)
    await service.change_password(user_id=current_user.id, payload=payload)
    _clear_auth_cookies(response=response, settings=settings)
    return MessageResponse(message="Password changed successfully. Please sign in again.")
