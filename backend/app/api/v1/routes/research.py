"""Authenticated, strictly owner-isolated routes for Phase 7 research reports & sources."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.dependencies.auth import require_employee_or_admin
from app.models.user import User
from app.schemas.research import (
    ResearchReportDetailResponse,
    ResearchReportListResponse,
    ResearchSourcesListResponse,
)
from app.services.research_service import ResearchService

router = APIRouter(prefix="/research", tags=["research"])


@router.get(
    "",
    response_model=ResearchReportListResponse,
    summary="List research reports owned by the authenticated user",
)
async def list_research_reports(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
) -> ResearchReportListResponse:
    """List persisted research report summaries scoped strictly to current_user."""
    service = ResearchService(db=db)
    return await service.list_reports(
        current_user=current_user,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{report_id}",
    response_model=ResearchReportDetailResponse,
    summary="Fetch full persisted research report and validated sources (owner-only)",
)
async def get_research_report(
    report_id: uuid.UUID,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
) -> ResearchReportDetailResponse:
    """Return full structured report cleanly or 404 if not owned by current_user."""
    service = ResearchService(db=db)
    return await service.get_report_detail(current_user=current_user, report_id=report_id)


@router.get(
    "/{report_id}/sources",
    response_model=ResearchSourcesListResponse,
    summary="Fetch deduplicated validated sources for an owned research report",
)
async def get_research_report_sources(
    report_id: uuid.UUID,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
) -> ResearchSourcesListResponse:
    """Return validated source list strictly if report belongs to current_user."""
    service = ResearchService(db=db)
    return await service.get_report_sources(current_user=current_user, report_id=report_id)
