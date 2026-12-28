"""User profile and RBAC-protected user management routes."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.dependencies.auth import get_current_user_allow_password_change, require_admin
from app.models.user import User
from app.schemas.user import UserListResponse, UserRead
from app.services.user_service import UserService

router = APIRouter(prefix="/users", tags=["users"])


@router.get(
    "/me",
    response_model=UserRead,
    summary="Get authenticated user profile",
)
async def get_me(
    current_user: User = Depends(get_current_user_allow_password_change),
) -> UserRead:
    """Return the authenticated user profile (allowed when password change is required)."""
    return UserRead.model_validate(current_user)


@router.get(
    "",
    response_model=UserListResponse,
    summary="List all user accounts (Admin only)",
)
async def list_users(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> UserListResponse:
    """Return paginated users; restricted strictly to administrators."""
    return await UserService(db).list_users(limit=limit, offset=offset)
