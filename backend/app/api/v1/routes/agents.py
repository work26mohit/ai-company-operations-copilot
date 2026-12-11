"""Authenticated API routes for Phase 3 LangGraph execution and telemetry."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.dependencies.auth import require_employee_or_admin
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
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AgentCapabilitiesResponse:
    """Inspect active models, limits, and safe tools without exposing API keys."""
    service = AgentExecutionService(db=db, settings=settings)
    return service.get_capabilities(user=current_user)


@router.post(
    "/run",
    response_model=AgentRunResponse,
    summary="Execute the Phase 3 LangGraph workflow for an authenticated user message",
)
async def run_agent(
    payload: AgentRunRequest,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AgentRunResponse:
    """Run intent classification, conditional routing, and safe tool calls."""
    service = AgentExecutionService(db=db, settings=settings)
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
