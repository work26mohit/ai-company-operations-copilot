"""User management business logic service."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.repositories.user_repository import UserRepository
from app.schemas.user import UserListResponse, UserRead


class UserService:
    """Provides user profile and administrative listing operations."""

    def __init__(self, db: AsyncSession) -> None:
        self._user_repo = UserRepository(db)

    async def get_profile(self, user_id: uuid.UUID) -> UserRead:
        """Return safe user profile for an existing user."""
        user = await self._user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundError("User not found")
        return UserRead.model_validate(user)

    async def list_users(self, *, limit: int = 50, offset: int = 0) -> UserListResponse:
        """List users with pagination."""
        users, total = await self._user_repo.list_users(limit=limit, offset=offset)
        return UserListResponse(
            items=[UserRead.model_validate(item) for item in users],
            total=total,
        )
