"""Admin-only sanitized security audit visibility routes (no raw user prompts/docs)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.dependencies.auth import require_admin
from app.llm.readiness import AIRuntimeReadinessManager, AIRuntimeState
from app.models.user import User
from app.security.audit import SecurityAuditService
from app.security.schemas import SecurityEventListResponse, SecuritySummaryResponse

router = APIRouter(prefix="/security", tags=["security"])


@router.get(
    "/summary",
    response_model=SecuritySummaryResponse,
    summary="Return sanitized 24-hour security metrics and recent events (Admin only)",
)
async def get_security_summary(
    request: Request,
    limit: int = Query(default=10, ge=1, le=50),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> SecuritySummaryResponse:
    """Expose aggregated security/guardrail counts strictly to active administrators."""
    readiness: AIRuntimeReadinessManager | None = getattr(request.app.state, "ai_readiness", None)
    ai_status = readiness.status.value if readiness is not None else AIRuntimeState.READY.value
    service = SecurityAuditService(db=db)
    return await service.get_admin_summary(ai_runtime_status=ai_status, recent_limit=limit)


@router.get(
    "/events",
    response_model=SecurityEventListResponse,
    summary="List paginated sanitized security audit events (Admin only)",
)
async def list_security_events(
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    category: str | None = Query(default=None, max_length=64),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> SecurityEventListResponse:
    """Return paginated sanitized security event metadata strictly to administrators."""
    service = SecurityAuditService(db=db)
    return await service.list_events(limit=limit, offset=offset, category=category)
