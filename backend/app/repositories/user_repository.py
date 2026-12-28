"""User database repository."""

import uuid
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User, UserRole


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class UserRepository:
    """Data access methods for User entities."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_by_id(
        self,
        user_id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> User | None:
        """Fetch a user by UUID primary key with optional row-level lock."""
        stmt = select(User).where(User.id == user_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        elif populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_email(
        self,
        email: str,
        *,
        for_update: bool = False,
    ) -> User | None:
        """Fetch a user by normalized lowercase email with optional row lock."""
        stmt = select(User).where(User.email == email.strip().lower())
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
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
        must_change_password: bool = False,
    ) -> User:
        """Stage a new User record in the current session."""
        user = User(
            email=email.strip().lower(),
            full_name=full_name,
            hashed_password=hashed_password,
            role=role,
            is_active=is_active,
            must_change_password=must_change_password,
            token_version=1,
        )
        self._db.add(user)
        await self._db.flush()
        await self._db.refresh(user)
        return user

    async def list_users(
        self,
        *,
        search: str | None = None,
        status_filter: str = "all",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[User], int]:
        """Return filtered, paginated users ordered newest-first alongside total count."""
        filters: list[Any] = []
        if status_filter == "active":
            filters.append(User.is_active.is_(True))
        elif status_filter == "inactive":
            filters.append(User.is_active.is_(False))

        if search and search.strip():
            escaped = f"%{_escape_like(search.strip())}%"
            filters.append(
                or_(
                    User.full_name.ilike(escaped, escape="\\"),
                    User.email.ilike(escaped, escape="\\"),
                )
            )

        total_stmt = select(func.count()).select_from(User).where(*filters)
        total_result = await self._db.execute(total_stmt)
        total = int(total_result.scalar_one())

        items_stmt = (
            select(User)
            .where(*filters)
            .order_by(User.created_at.desc(), User.email.asc())
            .limit(limit)
            .offset(offset)
        )
        items_result = await self._db.execute(items_stmt)
        return list(items_result.scalars().all()), total
