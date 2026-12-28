"""User profile and administrator employee management business logic service."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
)
from app.core.security import hash_password, verify_password_and_update
from app.models.user import User, UserRole
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.user import (
    AdminCreateEmployeeRequest,
    AdminResetPasswordRequest,
    AdminUserListResponse,
    UserListResponse,
    UserRead,
)
from app.security.audit import SecurityAuditService
from app.security.schemas import SecuritySeverity

logger = logging.getLogger(__name__)


class UserService:
    """Provides user profile and administrative employee management operations."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._user_repo = UserRepository(db)
        self._refresh_repo = RefreshTokenRepository(db)
        self._audit = SecurityAuditService(db)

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

    async def list_users_admin(
        self,
        *,
        search: str | None = None,
        status_filter: str = "all",
        limit: int = 20,
        offset: int = 0,
    ) -> AdminUserListResponse:
        """List users with search, active/inactive filtering, and pagination."""
        users, total = await self._user_repo.list_users(
            search=search,
            status_filter=status_filter,
            limit=limit,
            offset=offset,
        )
        return AdminUserListResponse(
            items=[UserRead.model_validate(item) for item in users],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def create_employee(
        self,
        *,
        admin: User,
        payload: AdminCreateEmployeeRequest,
    ) -> UserRead:
        """Provision a new employee account; never allows admin escalation."""
        if not admin.is_active or admin.role != UserRole.ADMIN:
            raise AuthorizationError("Only active administrators may create employee accounts.")

        existing = await self._user_repo.get_by_email(payload.email)
        if existing is not None:
            raise ConflictError("An account with this email already exists")

        password_hash = await asyncio.to_thread(hash_password, payload.temporary_password)
        try:
            created = await self._user_repo.create(
                email=payload.email,
                full_name=payload.full_name,
                hashed_password=password_hash,
                role=UserRole.EMPLOYEE,
                is_active=True,
                must_change_password=payload.must_change_password,
            )
            await self._audit.record_event(
                event_category="admin_user_management",
                severity=SecuritySeverity.LOW,
                policy_id="sec.admin.create_employee",
                reason_code="employee_created",
                action_outcome="allowed",
                user_id=created.id,
                actor_user_id=admin.id,
                route_path="/api/v1/admin/users",
            )
            await self._db.commit()
        except IntegrityError as exc:
            await self._db.rollback()
            raise ConflictError("An account with this email already exists") from exc

        logger.info(
            "Administrator provisioned employee account",
            extra={"actor_user_id": str(admin.id), "target_user_id": str(created.id)},
        )
        return UserRead.model_validate(created)

    async def update_employee_status(
        self,
        *,
        admin: User,
        target_user_id: uuid.UUID,
        is_active: bool,
    ) -> UserRead:
        """Activate or deactivate an employee account and revoke sessions on deactivation."""
        if not admin.is_active or admin.role != UserRole.ADMIN:
            raise AuthorizationError("Only active administrators may update account status.")
        if target_user_id == admin.id:
            raise AuthorizationError("Administrators cannot modify their own account status.")

        target = await self._user_repo.get_by_id(target_user_id, for_update=True)
        if target is None:
            raise NotFoundError("Employee account not found")
        if target.role != UserRole.EMPLOYEE:
            raise AuthorizationError(
                "Administrator accounts cannot be modified through employee management."
            )

        now = datetime.now(UTC)
        target.is_active = is_active
        if not is_active:
            target.token_version = int(target.token_version) + 1
            await self._refresh_repo.revoke_all_for_user(target.id, revoked_at=now)

        reason = "employee_activated" if is_active else "employee_deactivated"
        await self._audit.record_event(
            event_category="admin_user_management",
            severity=SecuritySeverity.MEDIUM,
            policy_id="sec.admin.user_status",
            reason_code=reason,
            action_outcome="allowed",
            user_id=target.id,
            actor_user_id=admin.id,
            route_path=f"/api/v1/admin/users/{target.id}/status",
        )
        await self._db.commit()
        await self._db.refresh(target)
        logger.info(
            "Administrator updated employee status",
            extra={
                "actor_user_id": str(admin.id),
                "target_user_id": str(target.id),
                "is_active": is_active,
            },
        )
        return UserRead.model_validate(target)

    async def reset_employee_password(
        self,
        *,
        admin: User,
        target_user_id: uuid.UUID,
        payload: AdminResetPasswordRequest,
    ) -> UserRead:
        """Reset an employee temporary password with admin re-auth and session revocation."""
        if not admin.is_active or admin.role != UserRole.ADMIN:
            raise AuthorizationError("Only active administrators may reset employee passwords.")
        if target_user_id == admin.id:
            raise AuthorizationError(
                "Administrators cannot reset their own password via employee management."
            )

        verified_admin, _ = await asyncio.to_thread(
            verify_password_and_update,
            payload.admin_current_password,
            admin.hashed_password,
        )
        if not verified_admin:
            await self._audit.record_event(
                event_category="admin_user_management",
                severity=SecuritySeverity.HIGH,
                policy_id="sec.admin.reset_password",
                reason_code="invalid_admin_password",
                action_outcome="blocked",
                user_id=target_user_id,
                actor_user_id=admin.id,
                route_path=f"/api/v1/admin/users/{target_user_id}/reset-password",
                commit=True,
            )
            raise AuthenticationError(
                "Administrator password verification failed",
                error_code="invalid_admin_password",
            )

        target = await self._user_repo.get_by_id(target_user_id, for_update=True)
        if target is None:
            raise NotFoundError("Employee account not found")
        if target.role != UserRole.EMPLOYEE:
            raise AuthorizationError(
                "Administrator accounts cannot be modified through employee management."
            )

        now = datetime.now(UTC)
        new_hash = await asyncio.to_thread(hash_password, payload.new_temporary_password)
        target.hashed_password = new_hash
        target.must_change_password = True
        target.token_version = int(target.token_version) + 1
        await self._refresh_repo.revoke_all_for_user(target.id, revoked_at=now)
        await self._audit.record_event(
            event_category="admin_user_management",
            severity=SecuritySeverity.MEDIUM,
            policy_id="sec.admin.reset_password",
            reason_code="employee_password_reset",
            action_outcome="allowed",
            user_id=target.id,
            actor_user_id=admin.id,
            route_path=f"/api/v1/admin/users/{target.id}/reset-password",
        )
        await self._db.commit()
        await self._db.refresh(target)
        logger.info(
            "Administrator reset employee password and invalidated sessions",
            extra={"actor_user_id": str(admin.id), "target_user_id": str(target.id)},
        )
        return UserRead.model_validate(target)
