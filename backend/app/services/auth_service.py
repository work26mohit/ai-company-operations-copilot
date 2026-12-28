"""Authentication business logic service."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AuthenticationError, ConflictError, ValidationAppError
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_dummy_password,
    verify_password_and_update,
)
from app.models.user import User, UserRole
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import AuthResponse, ChangePasswordRequest, LoginRequest, RegisterRequest
from app.schemas.user import UserRead
from app.security.audit import SecurityAuditService
from app.security.schemas import SecuritySeverity

logger = logging.getLogger(__name__)


class AuthService:
    """Handles user registration, login, refresh token rotation, and logout."""

    def __init__(self, db: AsyncSession, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._user_repo = UserRepository(db)
        self._refresh_repo = RefreshTokenRepository(db)

    async def register_employee(self, payload: RegisterRequest) -> UserRead:
        """Register a new standard employee account inside a transaction."""
        normalized_email = payload.email.strip().lower()
        existing = await self._user_repo.get_by_email(normalized_email)
        if existing is not None:
            raise ConflictError("An account with this email already exists")

        password_hash = await asyncio.to_thread(hash_password, payload.password)
        try:
            user = await self._user_repo.create(
                email=normalized_email,
                full_name=payload.full_name,
                hashed_password=password_hash,
                role=UserRole.EMPLOYEE,
                is_active=True,
            )
            await self._db.commit()
        except IntegrityError as exc:
            await self._db.rollback()
            raise ConflictError("An account with this email already exists") from exc

        logger.info("Registered new employee account", extra={"user_id": str(user.id)})
        return UserRead.model_validate(user)

    async def login(self, payload: LoginRequest) -> tuple[AuthResponse, str]:
        """Authenticate credentials and issue access + refresh tokens."""
        user = await self._user_repo.get_by_email(payload.email)
        if user is None:
            await asyncio.to_thread(verify_dummy_password, payload.password)
            raise AuthenticationError("Invalid email or password")

        verified, updated_hash = await asyncio.to_thread(
            verify_password_and_update, payload.password, user.hashed_password
        )
        if not verified:
            logger.warning("Failed login attempt", extra={"user_id": str(user.id)})
            raise AuthenticationError("Invalid email or password")

        if not user.is_active:
            logger.warning("Inactive user login rejected", extra={"user_id": str(user.id)})
            raise AuthenticationError("User account is inactive")

        if updated_hash is not None:
            user.hashed_password = updated_hash
            await self._db.flush()
            await self._db.refresh(user)

        auth_response, raw_refresh_token = await self._issue_session_tokens(user)
        await self._db.commit()
        logger.info("User logged in", extra={"user_id": str(user.id), "role": user.role.value})
        return auth_response, raw_refresh_token

    async def refresh_session(
        self,
        raw_refresh_token: str | None,
        *,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> tuple[AuthResponse, str]:
        """Validate and rotate a refresh token with reuse detection and lock ordering."""
        if not raw_refresh_token:
            raise AuthenticationError("Missing refresh token")

        now = datetime.now(UTC)
        token_hash = hash_refresh_token(raw_refresh_token)
        # Lock User first, then RefreshToken, matching change_password/reset/deactivation
        # to eliminate lock-order deadlocks and concurrent revocation races.
        owner_user_id = await self._refresh_repo.get_user_id_by_token_hash(token_hash)
        if owner_user_id is None:
            raise AuthenticationError("Invalid refresh token")

        user = await self._user_repo.get_by_id(owner_user_id, for_update=True)
        record = await self._refresh_repo.get_by_token_hash(token_hash, for_update=True)
        if record is None:
            raise AuthenticationError("Invalid refresh token")

        if record.revoked_at is not None:
            # Reuse of an already-rotated or logged-out token invalidates all sessions for safety.
            await self._refresh_repo.revoke_all_for_user(record.user_id, revoked_at=now)
            await self._db.commit()
            logger.warning(
                "Refresh token reuse detected; revoked all user sessions",
                extra={"user_id": str(record.user_id)},
            )
            raise AuthenticationError("Refresh token has already been used or revoked")

        expires_at = record.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)

        if expires_at <= now:
            await self._abort_if_disconnected(is_disconnected)
            await self._refresh_repo.revoke(record, revoked_at=now)
            await self._db.commit()
            raise AuthenticationError("Refresh token has expired")

        if user is None or not user.is_active:
            await self._abort_if_disconnected(is_disconnected)
            await self._refresh_repo.revoke(record, revoked_at=now)
            await self._db.commit()
            raise AuthenticationError("User account is inactive")

        await self._abort_if_disconnected(is_disconnected)
        await self._refresh_repo.revoke(record, revoked_at=now)
        auth_response, new_raw_refresh = await self._issue_session_tokens(user)
        await self._db.commit()
        logger.info("Refreshed user session", extra={"user_id": str(user.id)})
        return auth_response, new_raw_refresh

    async def _abort_if_disconnected(
        self,
        is_disconnected: Callable[[], Awaitable[bool]] | None,
    ) -> None:
        """Roll back without rotating or revoking if the client already disconnected."""
        if is_disconnected is not None and await is_disconnected():
            await self._db.rollback()
            raise AuthenticationError("Client disconnected before session rotation")

    async def change_password(
        self,
        *,
        user_id: uuid.UUID,
        payload: ChangePasswordRequest,
    ) -> None:
        """Atomically verify current password, rotate hash, bump token_version, and revoke."""
        audit = SecurityAuditService(self._db)
        user = await self._user_repo.get_by_id(user_id, for_update=True)
        if user is None or not user.is_active:
            raise AuthenticationError("User account is inactive")

        verified, _ = await asyncio.to_thread(
            verify_password_and_update,
            payload.current_password,
            user.hashed_password,
        )
        if not verified:
            await audit.record_event(
                event_category="account_security",
                severity=SecuritySeverity.MEDIUM,
                policy_id="sec.auth.change_password",
                reason_code="invalid_current_password",
                action_outcome="blocked",
                user_id=user.id,
                actor_user_id=user.id,
                route_path="/api/v1/auth/change-password",
                commit=True,
            )
            raise AuthenticationError(
                "Current password is incorrect",
                error_code="invalid_current_password",
            )

        if payload.new_password == payload.current_password:
            raise ValidationAppError(
                "New password must differ from current password",
                error_code="password_reuse",
            )

        now = datetime.now(UTC)
        new_hash = await asyncio.to_thread(hash_password, payload.new_password)
        user.hashed_password = new_hash
        user.must_change_password = False
        user.token_version = int(user.token_version) + 1
        await self._refresh_repo.revoke_all_for_user(user.id, revoked_at=now)
        await audit.record_event(
            event_category="account_security",
            severity=SecuritySeverity.MEDIUM,
            policy_id="sec.auth.change_password",
            reason_code="password_changed",
            action_outcome="allowed",
            user_id=user.id,
            actor_user_id=user.id,
            route_path="/api/v1/auth/change-password",
        )
        await self._db.commit()
        logger.info(
            "User password changed; all sessions invalidated",
            extra={"user_id": str(user.id)},
        )

    async def logout(self, raw_refresh_token: str | None) -> None:
        """Revoke the active refresh token on logout."""
        if not raw_refresh_token:
            return
        token_hash = hash_refresh_token(raw_refresh_token)
        record = await self._refresh_repo.get_by_token_hash(token_hash, for_update=True)
        if record is not None and record.revoked_at is None:
            await self._refresh_repo.revoke(record)
            await self._db.commit()
            logger.info("Revoked refresh token on logout", extra={"user_id": str(record.user_id)})

    async def _issue_session_tokens(self, user: User) -> tuple[AuthResponse, str]:
        """Generate an access JWT and persist a new hashed refresh token."""
        access_token, expires_in = create_access_token(
            user_id=user.id,
            role=user.role.value,
            settings=self._settings,
            token_version=int(user.token_version),
        )
        raw_refresh = generate_refresh_token()
        refresh_expires_at = datetime.now(UTC) + timedelta(
            days=self._settings.jwt_refresh_token_expire_days
        )
        await self._refresh_repo.create(
            user_id=user.id,
            token_hash=hash_refresh_token(raw_refresh),
            expires_at=refresh_expires_at,
        )
        return (
            AuthResponse(
                access_token=access_token,
                token_type="bearer",  # noqa: S106
                expires_in=expires_in,
                user=UserRead.model_validate(user),
            ),
            raw_refresh,
        )
