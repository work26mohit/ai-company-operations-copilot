"""Pydantic response schemas for Phase 7 research history, details, and validated sources."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.agents.research.schemas import ResearchPlan, ResearchReportOutput

ESTIMATED_CREDIT_NOTE = (
    "Estimated search credits (~1.0 per basic search attempt); "
    "provider usage fields are recorded separately when returned."
)


class ResearchSourceRead(BaseModel):
    """Persisted external source returned to authenticated report owners."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_reference: str
    title: str
    url: str
    canonical_url: str
    domain: str
    content_excerpt: str
    provider_relevance_score: float | None = None
    published_at: str | None = None
    retrieved_at: datetime | None = None
    search_query: str


class ResearchReportSummaryRead(BaseModel):
    """Summary metadata for a persisted ResearchReport."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_user_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    agent_run_id: uuid.UUID
    title: str
    objective: str
    status: str
    executive_summary: str
    search_attempt_count: int
    successful_search_count: int
    failed_search_count: int
    research_iteration_count: int
    source_count: int
    citation_count: int
    estimated_search_credits: float
    estimated_credits_note: str = ESTIMATED_CREDIT_NOTE
    duration_ms: int
    created_at: datetime
    updated_at: datetime


class ResearchReportListResponse(BaseModel):
    """Paginated owner-scoped list of persisted research reports."""

    items: list[ResearchReportSummaryRead]
    total: int
    limit: int
    offset: int


class ResearchReportDetailResponse(BaseModel):
    """Full persisted research report payload with structured sections and sources."""

    report: ResearchReportSummaryRead
    report_content: ResearchReportOutput | dict[str, Any]
    research_plan: ResearchPlan | dict[str, Any]
    sources: list[ResearchSourceRead] = Field(default_factory=list)


class ResearchSourcesListResponse(BaseModel):
    """Validated sources belonging strictly to an owner-authorized ResearchReport."""

    report_id: uuid.UUID
    items: list[ResearchSourceRead]
    total: int
