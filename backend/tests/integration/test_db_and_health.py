"""Integration tests for PostgreSQL constraints, cascade FKs, and Redis/DB health."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.models.refresh_token import RefreshToken
from app.models.user import User, UserRole
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.asyncio
async def test_database_unique_email_and_foreign_key_integrity(db_session: AsyncSession) -> None:
    user = User(
        email="fk-test@company.com",
        full_name="FK User",
        hashed_password=hash_password("Password123"),
        role=UserRole.EMPLOYEE,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    user_id = user.id

    duplicate = User(
        email="fk-test@company.com",
        full_name="Duplicate",
        hashed_password=hash_password("Password123"),
        role=UserRole.EMPLOYEE,
        is_active=True,
    )
    db_session.add(duplicate)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    # Nonexistent user_id must violate FK constraint.
    orphan = RefreshToken(
        user_id=uuid.uuid4(),
        token_hash="b" * 64,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db_session.add(orphan)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    # Deleting parent user cascades to refresh_tokens.
    valid_token = RefreshToken(
        user_id=user_id,
        token_hash="c" * 64,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db_session.add(valid_token)
    await db_session.commit()

    persisted_user = (
        await db_session.execute(select(User).where(User.id == user_id))
    ).scalar_one()
    await db_session.delete(persisted_user)
    await db_session.commit()

    remaining = (
        await db_session.execute(select(RefreshToken).where(RefreshToken.token_hash == "c" * 64))
    ).scalar_one_or_none()
    assert remaining is None


@pytest.mark.asyncio
async def test_health_endpoint_reports_postgres_and_redis(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "healthy"
    assert body["dependencies"]["database"] == "ok"
    assert body["dependencies"]["redis"] == "ok"
    # Ensure no connection strings or secrets leak.
    serialized = str(body).lower()
    assert "postgresql" not in serialized
    assert "password" not in serialized
