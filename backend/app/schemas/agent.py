"""Pydantic request and response schemas for Phase 3 agent execution and telemetry."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.agents.schemas import TokenUsageSummary, ToolExecutionSummary


class AgentRunRequest(BaseModel):
    """Authenticated agent execution request (trusted identity fields are strictly forbidden)."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=20000)


class AgentRunResponse(BaseModel):
    """Safe API response returned by POST /api/v1/agents/run."""

    run_id: uuid.UUID
    final_response: str
    detected_intent: str
    intent_confidence: float | None = None
    execution_status: str
    actual_provider: str | None = None
    actual_model: str | None = None
    fallback_used: bool = False
    tool_executions: list[ToolExecutionSummary] = Field(default_factory=list)
    token_usage: TokenUsageSummary = Field(default_factory=TokenUsageSummary)
    duration_ms: int


class ToolExecutionRead(BaseModel):
    """Persisted tool execution telemetry item."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tool_name: str
    execution_status: str
    duration_ms: int
    safe_error_category: str | None = None
    created_at: datetime


class AgentRunRead(BaseModel):
    """Safe persisted AgentRun summary scoped to owner_user_id."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_user_id: uuid.UUID
    request_id: str | None = None
    workflow_name: str
    detected_intent: str | None = None
    execution_status: str
    requested_model: str
    actual_provider: str | None = None
    actual_model: str | None = None
    fallback_used: bool
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    duration_ms: int | None = None
    safe_error_category: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
    tool_executions: list[ToolExecutionRead] = Field(default_factory=list)


class AgentRunListResponse(BaseModel):
    """Paginated list of user-owned agent runs."""

    items: list[AgentRunRead]
    total: int


class ToolCapabilityRead(BaseModel):
    """Public metadata for a permitted Phase 3 demonstration tool."""

    name: str
    description: str
    read_only: bool
    timeout_seconds: float


class AgentCapabilitiesResponse(BaseModel):
    """Active Phase 3 capabilities, model availability, and upcoming phases."""

    workflow_name: str
    active_phase: str
    primary_model: str
    primary_provider: str
    primary_configured: bool
    fallback_enabled: bool
    fallback_model: str | None = None
    fallback_provider: str | None = None
    fallback_configured: bool
    supported_intents: list[str]
    unavailable_future_intents: list[str]
    available_tools: list[ToolCapabilityRead]
    limits: dict[str, int]
