"""Structured schemas for Stage 1 spans and per-attempt LLM usage telemetry."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class SpanKind(StrEnum):
    """Canonical observability span categories across the platform."""

    HTTP_REQUEST = "http_request"
    AGENT_RUN = "agent_run"
    WORKFLOW = "workflow"
    WORKFLOW_NODE = "workflow_node"
    LLM_INVOCATION = "llm_invocation"
    LLM_ATTEMPT = "llm_attempt"
    RETRIEVAL = "retrieval"
    TOOL_EXECUTION = "tool_execution"
    APPROVAL_EVENT = "approval_event"
    RESEARCH_SEARCH = "research_search"


class SpanStatus(StrEnum):
    """Normalized execution outcome for spans."""

    OK = "ok"
    ERROR = "error"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"
    INTERRUPTED = "interrupted"


class TelemetryUsageSource(StrEnum):
    """Origin classification for token and cost metrics."""

    PROVIDER_REPORTED = "provider_reported"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"


class LLMInvocationStatus(StrEnum):
    """Normalized outcome for a single physical LLM provider attempt."""

    SUCCEEDED = "succeeded"
    PROVIDER_ERROR = "provider_error"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"


class SpanRecord(BaseModel):
    """Privacy-safe structured span emitted on span completion."""

    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    request_id: str | None = None
    agent_run_id: str | None = None
    user_id: str | None = None
    conversation_id: str | None = None
    thread_id: str | None = None
    tool_execution_id: str | None = None
    approval_id: str | None = None
    evaluation_run_id: str | None = None
    name: str
    kind: SpanKind
    status: SpanStatus
    started_at: str
    ended_at: str
    duration_ms: int = Field(ge=0)
    error_category: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class LLMUsageEventRecord(BaseModel):
    """Per-attempt LLM execution and token accounting record (non-double-counted)."""

    event_id: str
    invocation_id: str
    trace_id: str | None = None
    span_id: str | None = None
    parent_span_id: str | None = None
    request_id: str | None = None
    agent_run_id: str | None = None
    user_id: str | None = None
    conversation_id: str | None = None
    thread_id: str | None = None
    call_kind: Literal["chat", "structured"]
    operation_name: str
    primary_provider: str
    provider: str
    model: str
    attempt_number: int = Field(ge=1)
    repair_attempt: int = Field(default=0, ge=0)
    is_retry: bool = False
    is_fallback: bool = False
    status: LLMInvocationStatus
    started_at: str
    ended_at: str
    latency_ms: int = Field(ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    usage_source: TelemetryUsageSource = TelemetryUsageSource.UNAVAILABLE
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    error_category: str | None = None
    abandoned_executor_thread: bool = False
    counts_toward_totals: bool = True
