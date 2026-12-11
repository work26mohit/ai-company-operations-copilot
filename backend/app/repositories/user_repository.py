"""User database repository."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User, UserRole


class UserRepository:
    """Data access methods for User entities."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        """Fetch a user by UUID primary key."""
        stmt = select(User).where(User.id == user_id)
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> User | None:
        """Fetch a user by normalized lowercase email."""
        stmt = select(User).where(User.email == email.strip().lower())
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        email: str,
        full_name: str,
        hashed_password: str,
        role: UserRole = UserRole.EMPLOYEE,
        is_active: bool = True,
    ) -> User:
        """Stage a new User record in the current session."""
        user = User(
            email=email.strip().lower(),
            full_name=full_name,
            hashed_password=hashed_password,
            role=role,
            is_active=is_active,
        )
        self._db.add(user)
        await self._db.flush()
        await self._db.refresh(user)
        return user

    async def list_users(self, *, limit: int = 50, offset: int = 0) -> tuple[list[User], int]:
        """Return paginated users and total count."""
        total_stmt = select(func.count()).select_from(User)
        total_result = await self._db.execute(total_stmt)
        total = int(total_result.scalar_one())

        items_stmt = (
            select(User)
            .order_by(User.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        items_result = await self._db.execute(items_stmt)
        return list(items_result.scalars().all()), total
