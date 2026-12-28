"""FastAPI rate-limiting dependencies emitting sanitized security audit events."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.redis import RedisManager, get_redis_manager
from app.db.session import get_db
from app.dependencies.auth import (
    get_current_user_allow_password_change,
    require_admin,
    require_employee_or_admin,
)
from app.models.user import User
from app.security.audit import SecurityAuditService
from app.security.exceptions import RateLimiterUnavailableError, RateLimitExceededError
from app.security.rate_limiter import RedisRateLimiter, resolve_client_ip
from app.security.schemas import SecuritySeverity


def enforce_public_rate_limit(
    policy_group: str,
    limit_selector: Callable[[Settings], int],
) -> Callable[..., Coroutine[Any, Any, None]]:
    """Enforce per-IP Redis rate limit on unauthenticated or cookie-lifecycle routes."""

    async def _dependency(
        request: Request,
        settings: Settings = Depends(get_settings),
        redis_manager: RedisManager = Depends(get_redis_manager),
        db: AsyncSession = Depends(get_db),
    ) -> None:
        limiter = RedisRateLimiter(redis_manager=redis_manager, settings=settings)
        client_ip = resolve_client_ip(request, settings)
        try:
            await limiter.check_limit(
                policy_group=policy_group,
                subject_key=f"ip:{client_ip}",
                limit=limit_selector(settings),
            )
        except (RateLimitExceededError, RateLimiterUnavailableError) as exc:
            audit = SecurityAuditService(db=db)
            await audit.record_event(
                event_category="rate_limit_rejection",
                severity=(
                    SecuritySeverity.MEDIUM
                    if isinstance(exc, RateLimitExceededError)
                    else SecuritySeverity.HIGH
                ),
                policy_id=f"sec.rate_limit.{policy_group}",
                reason_code=exc.error_code,
                action_outcome="blocked",
                route_path=request.url.path,
                commit=True,
            )
            raise

    return _dependency


def enforce_user_rate_limit(
    policy_group: str,
    limit_selector: Callable[[Settings], int],
    *,
    require_admin_user: bool = False,
    allow_must_change_password: bool = False,
) -> Callable[..., Coroutine[Any, Any, User]]:
    """Authenticate user AND enforce atomic per-user Redis rate limit."""
    if require_admin_user and allow_must_change_password:
        raise ValueError("Admin endpoints cannot bypass forced password change enforcement.")
    user_dep = (
        get_current_user_allow_password_change
        if allow_must_change_password
        else (require_admin if require_admin_user else require_employee_or_admin)
    )

    async def _dependency(
        request: Request,
        current_user: User = Depends(user_dep),
        settings: Settings = Depends(get_settings),
        redis_manager: RedisManager = Depends(get_redis_manager),
        db: AsyncSession = Depends(get_db),
    ) -> User:
        limiter = RedisRateLimiter(redis_manager=redis_manager, settings=settings)
        try:
            await limiter.check_limit(
                policy_group=policy_group,
                subject_key=f"user:{current_user.id}",
                limit=limit_selector(settings),
            )
        except (RateLimitExceededError, RateLimiterUnavailableError) as exc:
            audit = SecurityAuditService(db=db)
            await audit.record_event(
                event_category="rate_limit_rejection",
                severity=(
                    SecuritySeverity.MEDIUM
                    if isinstance(exc, RateLimitExceededError)
                    else SecuritySeverity.HIGH
                ),
                policy_id=f"sec.rate_limit.{policy_group}",
                reason_code=exc.error_code,
                action_outcome="blocked",
                user_id=current_user.id,
                route_path=request.url.path,
                commit=True,
            )
            raise
        return current_user

    return _dependency
