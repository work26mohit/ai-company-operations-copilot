"""Structured security event logging and sanitized PostgreSQL audit persistence."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import correlation_id_ctx
from app.models.security_event import SecurityEvent
from app.security.schemas import (
    SecurityEventListResponse,
    SecurityEventRead,
    SecuritySeverity,
    SecuritySummaryResponse,
)

logger = logging.getLogger(__name__)


class SecurityAuditService:
    """Records strictly non-sensitive security audit events and serves admin summaries."""

    def __init__(self, db: AsyncSession | None = None) -> None:
        self._db = db

    async def record_event(
        self,
        *,
        event_category: str,
        severity: SecuritySeverity,
        policy_id: str,
        reason_code: str,
        action_outcome: str,
        user_id: uuid.UUID | None = None,
        actor_user_id: uuid.UUID | None = None,
        agent_run_id: uuid.UUID | None = None,
        route_path: str | None = None,
        duration_ms: int = 0,
        commit: bool = False,
    ) -> str:
        """Emit structured security JSON log and optionally persist sanitized PostgreSQL row."""
        event_id = f"sec-{uuid.uuid4()}"
        req_id = correlation_id_ctx.get()

        log_fn = (
            logger.warning
            if severity in (SecuritySeverity.HIGH, SecuritySeverity.CRITICAL)
            else logger.info
        )
        log_fn(
            "Security audit event",
            extra={
                "event_id": event_id,
                "request_id": req_id,
                "agent_run_id": str(agent_run_id) if agent_run_id else None,
                "user_id": str(user_id) if user_id else None,
                "actor_user_id": str(actor_user_id) if actor_user_id else None,
                "event_category": event_category,
                "severity": severity.value,
                "policy_id": policy_id,
                "reason_code": reason_code,
                "action_outcome": action_outcome,
                "route_path": route_path,
                "duration_ms": duration_ms,
            },
        )

        if self._db is not None:
            row = SecurityEvent(
                event_id=event_id,
                request_id=req_id,
                agent_run_id=agent_run_id,
                user_id=user_id,
                actor_user_id=actor_user_id,
                event_category=event_category[:64],
                severity=severity.value[:16],
                policy_id=policy_id[:64],
                reason_code=reason_code[:64],
                action_outcome=action_outcome[:32],
                route_path=route_path[:128] if route_path else None,
                duration_ms=max(0, int(duration_ms)),
            )
            self._db.add(row)
            if commit:
                await self._db.commit()
        return event_id

    async def get_admin_summary(
        self,
        *,
        ai_runtime_status: str,
        recent_limit: int = 10,
    ) -> SecuritySummaryResponse:
        """Return sanitized 24-hour security counters and recent metadata for Admins."""
        if self._db is None:
            return SecuritySummaryResponse(
                total_events_24h=0,
                blocked_requests_24h=0,
                rate_limit_events_24h=0,
                ai_runtime_status=ai_runtime_status,
                category_counts={},
                recent_events=[],
            )

        since = datetime.now(UTC) - timedelta(hours=24)

        total_events = int(
            (
                await self._db.execute(
                    select(func.count(SecurityEvent.id)).where(SecurityEvent.created_at >= since)
                )
            ).scalar_one()
        )
        blocked_count = int(
            (
                await self._db.execute(
                    select(func.count(SecurityEvent.id)).where(
                        SecurityEvent.created_at >= since,
                        SecurityEvent.action_outcome.in_(("blocked", "denied", "requires_review")),
                    )
                )
            ).scalar_one()
        )
        rate_limit_count = int(
            (
                await self._db.execute(
                    select(func.count(SecurityEvent.id)).where(
                        SecurityEvent.created_at >= since,
                        SecurityEvent.event_category == "rate_limit_rejection",
                    )
                )
            ).scalar_one()
        )

        cat_rows = (
            await self._db.execute(
                select(SecurityEvent.event_category, func.count(SecurityEvent.id))
                .where(SecurityEvent.created_at >= since)
                .group_by(SecurityEvent.event_category)
            )
        ).all()
        category_counts = {str(cat): int(cnt) for cat, cnt in cat_rows}

        recent_rows = (
            await self._db.execute(
                select(SecurityEvent)
                .order_by(desc(SecurityEvent.created_at))
                .limit(recent_limit)
            )
        ).scalars().all()

        return SecuritySummaryResponse(
            total_events_24h=total_events,
            blocked_requests_24h=blocked_count,
            rate_limit_events_24h=rate_limit_count,
            ai_runtime_status=ai_runtime_status,
            category_counts=category_counts,
            recent_events=[SecurityEventRead.model_validate(item) for item in recent_rows],
        )

    async def list_events(
        self,
        *,
        limit: int = 25,
        offset: int = 0,
        category: str | None = None,
    ) -> SecurityEventListResponse:
        """List paginated sanitized security audit records for Admins."""
        if self._db is None:
            return SecurityEventListResponse(items=[], total=0, limit=limit, offset=offset)

        filters = []
        if category and category.strip():
            filters.append(SecurityEvent.event_category == category.strip())

        total = int(
            (
                await self._db.execute(select(func.count(SecurityEvent.id)).where(*filters))
            ).scalar_one()
        )
        rows = (
            await self._db.execute(
                select(SecurityEvent)
                .where(*filters)
                .order_by(desc(SecurityEvent.created_at))
                .limit(limit)
                .offset(offset)
            )
        ).scalars().all()

        return SecurityEventListResponse(
            items=[SecurityEventRead.model_validate(r) for r in rows],
            total=total,
            limit=limit,
            offset=offset,
        )
