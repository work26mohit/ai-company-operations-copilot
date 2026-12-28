"""Authentication, RBAC, and CSRF FastAPI dependencies."""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError, AuthorizationError
from app.core.security import decode_access_token, verify_csrf_tokens
from app.db.session import get_db
from app.models.user import User, UserRole
from app.repositories.user_repository import UserRepository

_bearer_scheme = HTTPBearer(auto_error=False)


async def _authenticate_user_token(
    *,
    credentials: HTTPAuthorizationCredentials | None,
    db: AsyncSession,
    settings: Settings,
    allow_password_change_required: bool,
) -> User:
    """Validate Bearer JWT, token_version, active status, and forced password policy."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError("Missing bearer authentication token")

    payload = decode_access_token(credentials.credentials, settings)
    user = await UserRepository(db).get_by_id(payload.user_id)
    if user is None:
        raise AuthenticationError("Authenticated user no longer exists")
    if not user.is_active:
        raise AuthenticationError("User account is inactive")
    if payload.token_version != user.token_version:
        raise AuthenticationError("Authentication token has been revoked")
    if not allow_password_change_required and user.must_change_password:
        raise AuthorizationError(
            "Password change required before accessing this resource.",
            error_code="password_change_required",
        )
    return user


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """Authenticate Bearer JWT and require active user with no pending password reset."""
    return await _authenticate_user_token(
        credentials=credentials,
        db=db,
        settings=settings,
        allow_password_change_required=False,
    )


async def get_current_user_allow_password_change(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """Authenticate Bearer JWT for /users/me and /auth/change-password even when restricted."""
    return await _authenticate_user_token(
        credentials=credentials,
        db=db,
        settings=settings,
        allow_password_change_required=True,
    )


def require_roles(
    *allowed_roles: UserRole,
) -> Callable[..., Coroutine[Any, Any, User]]:
    """Create a FastAPI dependency enforcing role-based access control."""

    async def _role_dependency(
        current_user: User = Depends(get_current_user),
    ) -> User:
        if current_user.role not in allowed_roles:
            raise AuthorizationError("You do not have permission to perform this action")
        return current_user

    return _role_dependency


require_admin = require_roles(UserRole.ADMIN)
require_employee_or_admin = require_roles(UserRole.EMPLOYEE, UserRole.ADMIN)


async def verify_csrf_for_cookie_auth(
    request: Request,
    x_csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
    settings: Settings = Depends(get_settings),
) -> None:
    """Protect cookie-authenticated endpoints against cross-site request forgery."""
    origin = request.headers.get("origin")
    if origin and settings.backend_cors_origins:
        normalized_origin = origin.rstrip("/")
        if (
            "*" not in settings.backend_cors_origins
            and normalized_origin not in settings.backend_cors_origins
        ):
            raise AuthenticationError("Request origin is not permitted")

    cookie_csrf = request.cookies.get(settings.csrf_cookie_name)
    if not verify_csrf_tokens(cookie_csrf, x_csrf_token):
        raise AuthenticationError("CSRF verification failed")


async def verify_csrf_if_cookie_present(
    request: Request,
    x_csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
    settings: Settings = Depends(get_settings),
) -> None:
    """Validate browser Origin and double-submit CSRF token when cookie auth or header is used."""
    origin = request.headers.get("origin")
    if origin and settings.backend_cors_origins:
        normalized_origin = origin.rstrip("/")
        if (
            "*" not in settings.backend_cors_origins
            and normalized_origin not in settings.backend_cors_origins
        ):
            raise AuthenticationError("Request origin is not permitted")

    cookie_csrf = request.cookies.get(settings.csrf_cookie_name)
    has_bearer = (request.headers.get("authorization") or "").lower().startswith("bearer ")
    # Cookie-only requests and browser clients sending X-CSRF-Token must pass double-submit check.
    if (cookie_csrf and not has_bearer) or x_csrf_token is not None:
        if not verify_csrf_tokens(cookie_csrf, x_csrf_token):
            raise AuthenticationError("CSRF verification failed")
