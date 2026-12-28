"""Administrator-only employee account management API routes."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.dependencies.auth import require_admin, verify_csrf_if_cookie_present
from app.dependencies.security import enforce_user_rate_limit
from app.models.user import User
from app.schemas.user import (
    AdminCreateEmployeeRequest,
    AdminResetPasswordRequest,
    AdminResetPasswordResponse,
    AdminUserListResponse,
    AdminUserStatusUpdateRequest,
    UserRead,
)
from app.services.user_service import UserService

router = APIRouter(prefix="/admin/users", tags=["admin-users"])


@router.get(
    "",
    response_model=AdminUserListResponse,
    summary="List workspace users with search, status filtering, and pagination (Admin only)",
)
async def list_admin_users(
    search: str | None = Query(default=None, max_length=120),
    status_filter: Literal["all", "active", "inactive"] = Query(default="all", alias="status"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> AdminUserListResponse:
    """Return paginated user accounts strictly to active administrators."""
    return await UserService(db).list_users_admin(
        search=search,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf_if_cookie_present)],
    summary="Create a new employee account with temporary password (Admin only)",
)
async def create_employee_account(
    payload: AdminCreateEmployeeRequest,
    admin_user: User = Depends(
        enforce_user_rate_limit(
            "admin_user_mutation",
            lambda s: s.rate_limit_admin_user_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
) -> UserRead:
    """Provision an employee account on behalf of an administrator."""
    return await UserService(db).create_employee(admin=admin_user, payload=payload)


@router.patch(
    "/{user_id}/status",
    response_model=UserRead,
    dependencies=[Depends(verify_csrf_if_cookie_present)],
    summary="Activate or deactivate an employee account (Admin only)",
)
async def update_employee_status(
    user_id: uuid.UUID,
    payload: AdminUserStatusUpdateRequest,
    admin_user: User = Depends(
        enforce_user_rate_limit(
            "admin_user_mutation",
            lambda s: s.rate_limit_admin_user_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
) -> UserRead:
    """Toggle an employee account's active status and revoke sessions on deactivation."""
    return await UserService(db).update_employee_status(
        admin=admin_user,
        target_user_id=user_id,
        is_active=payload.is_active,
    )


@router.post(
    "/{user_id}/reset-password",
    response_model=AdminResetPasswordResponse,
    dependencies=[Depends(verify_csrf_if_cookie_present)],
    summary="Reset an employee password with admin verification (Admin only)",
)
async def reset_employee_password(
    user_id: uuid.UUID,
    payload: AdminResetPasswordRequest,
    admin_user: User = Depends(
        enforce_user_rate_limit(
            "admin_user_mutation",
            lambda s: s.rate_limit_admin_user_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
) -> AdminResetPasswordResponse:
    """Issue a temporary employee password, force change on next login, and revoke sessions."""
    updated = await UserService(db).reset_employee_password(
        admin=admin_user,
        target_user_id=user_id,
        payload=payload,
    )
    return AdminResetPasswordResponse(
        message="Employee password reset successfully. All active sessions have been revoked.",
        user=updated,
    )
