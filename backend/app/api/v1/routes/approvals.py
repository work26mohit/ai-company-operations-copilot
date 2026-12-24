"""Authenticated API routes for Phase 6 human-in-the-loop approval workflows."""

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.checkpointer import get_checkpoint_saver
from app.db.redis import RedisManager, get_redis_manager
from app.db.session import get_db
from app.dependencies.auth import (
    require_employee_or_admin,
    verify_csrf_if_cookie_present,
)
from app.dependencies.security import enforce_user_rate_limit
from app.models.user import User
from app.schemas.approval import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalDetailResponse,
    ApprovalListResponse,
)
from app.services.agent_service import AgentExecutionService
from app.services.approval_service import ApprovalService

router = APIRouter(prefix="/approvals", tags=["approvals"])


@router.get(
    "",
    response_model=ApprovalListResponse,
    summary="List approval requests (employees see own; admins see team queue)",
)
async def list_approvals(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ApprovalListResponse:
    """List HITL approval requests enforcing role-appropriate visibility."""
    service = ApprovalService(db=db, settings=settings)
    validated_status = service.assert_valid_status_filter(status_filter)
    return await service.list_approvals(
        current_user=current_user,
        status_filter=validated_status,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{approval_id}",
    response_model=ApprovalDetailResponse,
    summary="Get approval details and chronological audit trail",
)
async def get_approval_detail(
    approval_id: uuid.UUID,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ApprovalDetailResponse:
    """Return approval details and audit logs to requester or Admin reviewer."""
    service = ApprovalService(db=db, settings=settings)
    return await service.get_approval_detail(
        current_user=current_user,
        approval_id=approval_id,
    )


@router.post(
    "/{approval_id}/approve",
    response_model=ApprovalDecisionResponse,
    summary="Approve a pending action (Admin only, requester != approver) and resume LangGraph",
    dependencies=[Depends(verify_csrf_if_cookie_present)],
)
async def approve_request(
    approval_id: uuid.UUID,
    request: Request,
    payload: ApprovalDecisionRequest | None = None,
    current_admin: User = Depends(
        enforce_user_rate_limit(
            "approval_mutation",
            lambda s: s.rate_limit_approval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    redis_manager: RedisManager = Depends(get_redis_manager),
) -> ApprovalDecisionResponse:
    """Authorize and execute an approved business write via LangGraph Command(resume=...)."""
    exec_service = AgentExecutionService(
        db=db,
        settings=settings,
        checkpointer=get_checkpoint_saver(request),
        redis_manager=redis_manager,
        tracer=getattr(request.app.state, "observability_tracer", None),
    )
    return await exec_service.decide_approval(
        approval_id=approval_id,
        actor=current_admin,
        decision="approve",
        reason=payload.reason if payload else None,
    )


@router.post(
    "/{approval_id}/reject",
    response_model=ApprovalDecisionResponse,
    summary="Reject a pending action (Admin only, requester != approver) and resume LangGraph",
    dependencies=[Depends(verify_csrf_if_cookie_present)],
)
async def reject_request(
    approval_id: uuid.UUID,
    request: Request,
    payload: ApprovalDecisionRequest | None = None,
    current_admin: User = Depends(
        enforce_user_rate_limit(
            "approval_mutation",
            lambda s: s.rate_limit_approval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    redis_manager: RedisManager = Depends(get_redis_manager),
) -> ApprovalDecisionResponse:
    """Reject a pending approval without mutating any business records."""
    exec_service = AgentExecutionService(
        db=db,
        settings=settings,
        checkpointer=get_checkpoint_saver(request),
        redis_manager=redis_manager,
        tracer=getattr(request.app.state, "observability_tracer", None),
    )
    return await exec_service.decide_approval(
        approval_id=approval_id,
        actor=current_admin,
        decision="reject",
        reason=payload.reason if payload else None,
    )


@router.post(
    "/{approval_id}/cancel",
    response_model=ApprovalDecisionResponse,
    summary="Cancel your own pending approval request",
    dependencies=[Depends(verify_csrf_if_cookie_present)],
)
async def cancel_request(
    approval_id: uuid.UUID,
    request: Request,
    payload: ApprovalDecisionRequest | None = None,
    current_user: User = Depends(
        enforce_user_rate_limit("approval_mutation", lambda s: s.rate_limit_approval_per_window)
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    redis_manager: RedisManager = Depends(get_redis_manager),
) -> ApprovalDecisionResponse:
    """Allow the requesting owner to cancel their own pending approval cleanly."""
    exec_service = AgentExecutionService(
        db=db,
        settings=settings,
        checkpointer=get_checkpoint_saver(request),
        redis_manager=redis_manager,
        tracer=getattr(request.app.state, "observability_tracer", None),
    )
    return await exec_service.cancel_approval(
        approval_id=approval_id,
        actor=current_user,
        reason=payload.reason if payload else None,
    )


@router.post(
    "/{approval_id}/recover",
    response_model=ApprovalDecisionResponse,
    summary="Reconcile or recover an interrupted/incomplete approval workflow (Admin only)",
    dependencies=[Depends(verify_csrf_if_cookie_present)],
)
async def recover_request(
    approval_id: uuid.UUID,
    request: Request,
    current_admin: User = Depends(
        enforce_user_rate_limit(
            "approval_mutation",
            lambda s: s.rate_limit_approval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    redis_manager: RedisManager = Depends(get_redis_manager),
) -> ApprovalDecisionResponse:
    """Idempotently recover an approval left in approved/executing/interrupted state."""
    exec_service = AgentExecutionService(
        db=db,
        settings=settings,
        checkpointer=get_checkpoint_saver(request),
        redis_manager=redis_manager,
        tracer=getattr(request.app.state, "observability_tracer", None),
    )
    return await exec_service.recover_approval(
        approval_id=approval_id,
        actor=current_admin,
    )
