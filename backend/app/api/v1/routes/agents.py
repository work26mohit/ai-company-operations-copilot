"""Authenticated API routes for Phase 3 LangGraph execution and telemetry."""

import uuid

from fastapi import APIRouter, Depends, Query, Request
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.checkpointer import get_checkpoint_saver
from app.db.redis import RedisManager, get_redis_manager
from app.db.session import get_db
from app.dependencies.auth import require_employee_or_admin, verify_csrf_if_cookie_present
from app.dependencies.security import enforce_user_rate_limit
from app.llm.readiness import AIRuntimeReadinessManager
from app.models.user import User
from app.schemas.agent import (
    AgentCapabilitiesResponse,
    AgentRunListResponse,
    AgentRunRead,
    AgentRunRequest,
    AgentRunResponse,
)
from app.services.agent_service import AgentExecutionService

router = APIRouter(prefix="/agents", tags=["agents"])


@router.get(
    "/capabilities",
    response_model=AgentCapabilitiesResponse,
    summary="Return active Phase 3 LLM capabilities and permitted tools",
)
async def get_agent_capabilities(
    request: Request,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AgentCapabilitiesResponse:
    """Inspect active models, limits, and safe tools without exposing API keys."""
    readiness: AIRuntimeReadinessManager | None = getattr(request.app.state, "ai_readiness", None)
    service = AgentExecutionService(db=db, settings=settings, readiness_manager=readiness)
    return service.get_capabilities(user=current_user)


@router.post(
    "/run",
    response_model=AgentRunResponse,
    summary="Execute the Phase 6 LangGraph workflow with optional conversation and HITL state",
    dependencies=[Depends(verify_csrf_if_cookie_present)],
)
async def run_agent(
    payload: AgentRunRequest,
    request: Request,
    current_user: User = Depends(
        enforce_user_rate_limit("agent_run", lambda s: s.rate_limit_agent_per_window)
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    redis_manager: RedisManager = Depends(get_redis_manager),
) -> AgentRunResponse:
    """Run intent classification, persistent memory, conditional routing, and HITL interrupts."""
    search_http_client = getattr(request.app.state, "tavily_client", None)
    checkpointer: BaseCheckpointSaver | None = get_checkpoint_saver(request)  # type: ignore[type-arg]
    readiness: AIRuntimeReadinessManager | None = getattr(request.app.state, "ai_readiness", None)
    checkpoint_manager = getattr(request.app.state, "checkpoint_manager", None)
    tracer = getattr(request.app.state, "observability_tracer", None)
    service = AgentExecutionService(
        db=db,
        settings=settings,
        search_http_client=search_http_client,
        checkpointer=checkpointer,
        redis_manager=redis_manager,
        readiness_manager=readiness,
        checkpoint_manager=checkpoint_manager,
        tracer=tracer,
    )
    return await service.run_agent(user=current_user, payload=payload)


@router.get(
    "/runs",
    response_model=AgentRunListResponse,
    summary="List agent runs owned by the authenticated user",
)
async def list_agent_runs(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AgentRunListResponse:
    """List execution telemetry strictly scoped to current_user."""
    service = AgentExecutionService(db=db, settings=settings)
    return await service.list_runs(
        owner_user_id=current_user.id,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/runs/{run_id}",
    response_model=AgentRunRead,
    summary="Get telemetry details for an owned agent run",
)
async def get_agent_run(
    run_id: uuid.UUID,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AgentRunRead:
    """Return execution summary strictly if owned by current_user."""
    service = AgentExecutionService(db=db, settings=settings)
    return await service.get_run(run_id=run_id, owner_user_id=current_user.id)
