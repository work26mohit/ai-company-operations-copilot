"""Refresh token database repository."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.refresh_token import RefreshToken


class RefreshTokenRepository:
    """Data access methods for hashed RefreshToken entities."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
    ) -> RefreshToken:
        """Insert a hashed refresh token record."""
        record = RefreshToken(
            user_id=user_id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        self._db.add(record)
        await self._db.flush()
        return record

    async def get_user_id_by_token_hash(self, token_hash: str) -> uuid.UUID | None:
        """Lookup the owning user_id for a refresh token hash without caching the ORM row."""
        stmt = select(RefreshToken.user_id).where(RefreshToken.token_hash == token_hash)
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_token_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> RefreshToken | None:
        """Lookup a refresh token record by its SHA-256 hash."""
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()

    async def revoke(self, record: RefreshToken, *, revoked_at: datetime | None = None) -> None:
        """Mark a single refresh token record as revoked."""
        if record.revoked_at is None:
            record.revoked_at = revoked_at or datetime.now(UTC)
            await self._db.flush()

    async def revoke_all_for_user(
        self,
        user_id: uuid.UUID,
        *,
        revoked_at: datetime | None = None,
    ) -> None:
        """Revoke all active refresh tokens belonging to a user (reuse defense)."""
        ts = revoked_at or datetime.now(UTC)
        stmt = (
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=ts)
        )
        await self._db.execute(stmt)
