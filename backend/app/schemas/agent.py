"""Pydantic request and response schemas for Phase 3 agent execution and telemetry."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.research.schemas import NormalizedResearchSource, ResearchReportOutput
from app.agents.schemas import CitationReference, TokenUsageSummary, ToolExecutionSummary
from app.schemas.approval import PendingApprovalSummary
from app.schemas.business import BusinessRecordReference


class AgentRunRequest(BaseModel):
    """Authenticated agent execution request (trusted identity fields are strictly forbidden)."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=20000)
    conversation_id: uuid.UUID | None = Field(
        default=None,
        description="Optional owned conversation ID for persistent multi-turn execution.",
    )


class AgentRunResponse(BaseModel):
    """Safe API response returned by POST /api/v1/agents/run."""

    run_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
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
    answer_status: Literal["answered", "partial_answer", "insufficient_evidence"] | None = None
    citations: list[CitationReference] = Field(default_factory=list)
    retrieval_mode: Literal["hybrid", "vector", "keyword"] | None = None
    retrieved_chunk_count: int | None = None
    retrieval_duration_ms: int | None = None
    generation_duration_ms: int | None = None
    operations_status: (
        Literal[
            "completed",
            "partial",
            "not_found",
            "insufficient_info",
            "read_only_refusal",
            "pending_approval",
            "approved_executed",
            "rejected",
            "cancelled",
            "expired",
            "approval_failed",
            "pending_reconciliation",
        ]
        | None
    ) = None
    business_references: list[BusinessRecordReference] = Field(default_factory=list)
    requires_approval: bool = False
    pending_approval: PendingApprovalSummary | None = None
    research_report_id: uuid.UUID | None = None
    research_status: Literal["completed", "partial", "insufficient_evidence", "failed"] | None = (
        None
    )
    research_report: ResearchReportOutput | dict[str, Any] | None = None
    research_sources: list[NormalizedResearchSource] = Field(default_factory=list)
    research_source_count: int | None = None
    research_citation_count: int | None = None
    research_search_attempt_count: int | None = None
    research_iteration_count: int | None = None
    research_duration_ms: int | None = None
    estimated_search_credits: float | None = None
    research_stages_completed: list[str] = Field(default_factory=list)
    guardrail_action: str | None = None
    guardrail_reason_code: str | None = None
    output_redacted_count: int | None = None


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
    trace_id: str | None = None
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
    estimated_cost_usd: float | None = None
    duration_ms: int | None = None
    safe_error_category: str | None = None
    retrieval_mode: str | None = None
    retrieval_duration_ms: int | None = None
    retrieved_candidate_count: int | None = None
    selected_evidence_count: int | None = None
    citation_count: int | None = None
    answer_status: str | None = None
    generation_duration_ms: int | None = None
    operations_status: str | None = None
    business_reference_count: int | None = None
    conversation_id: uuid.UUID | None = None
    approval_request_id: uuid.UUID | None = None
    approval_wait_ms: int | None = None
    research_report_id: uuid.UUID | None = None
    research_status: str | None = None
    search_attempt_count: int | None = None
    successful_search_count: int | None = None
    failed_search_count: int | None = None
    research_iteration_count: int | None = None
    research_source_count: int | None = None
    research_citation_count: int | None = None
    estimated_search_credits: float | None = None
    search_duration_ms: int | None = None
    guardrail_action: str | None = None
    guardrail_reason_code: str | None = None
    output_redacted_count: int | None = None
    created_at: datetime
    completed_at: datetime | None = None
    tool_executions: list[ToolExecutionRead] = Field(default_factory=list)


class AgentRunListResponse(BaseModel):
    """Paginated list of user-owned agent runs."""

    items: list[AgentRunRead]
    total: int


class ToolCapabilityRead(BaseModel):
    """Public metadata for a permitted tool."""

    name: str
    description: str
    read_only: bool
    action_classification: Literal["read_only", "approval_required"] = "read_only"
    timeout_seconds: float
    tool_category: Literal["general", "operations", "research"] = "general"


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
    research_configured: bool = False
    research_search_depth: str = "basic"
    ai_runtime_status: str = "ready"
    supported_intents: list[str]
    unavailable_future_intents: list[str]
    available_tools: list[ToolCapabilityRead]
    limits: dict[str, int]
