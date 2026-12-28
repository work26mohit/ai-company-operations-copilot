"""Typed Pydantic schemas and enums for security guardrail policies and events."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class GuardrailAction(StrEnum):
    """Normalized decision returned by every guardrail policy check."""

    ALLOWED = "allowed"
    BLOCKED = "blocked"
    SANITIZED = "sanitized"
    REQUIRES_REVIEW = "requires_review"


class SecuritySeverity(StrEnum):
    """Severity classification for guardrail decisions and security events."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class DataBoundary(StrEnum):
    """Trust boundary governing context-aware PII and secret handling."""

    INTERNAL_WORKFLOW = "internal_workflow"
    EXTERNAL_LLM = "external_llm"
    EXTERNAL_SEARCH = "external_search"
    APPLICATION_LOG = "application_log"
    USER_OUTPUT = "user_output"


class SensitiveFinding(BaseModel):
    """Normalized descriptor of a sensitive pattern match without storing raw secrets."""

    model_config = ConfigDict(frozen=True)

    category: str  # pii | auth_secret | financial_id | business_identifier
    pattern_name: str


class GuardrailDecision(BaseModel):
    """Typed outcome of a single input, outbound, or output policy evaluation."""

    model_config = ConfigDict(frozen=True)

    action: GuardrailAction
    reason_code: str
    policy_id: str
    severity: SecuritySeverity = SecuritySeverity.LOW
    detected_categories: list[str] = Field(default_factory=list)
    safe_message: str = "Request allowed."
    processing_duration_ms: int = 0
    sanitized_text: str | None = None
    redaction_count: int = 0


class SecurityEventCreate(BaseModel):
    """Non-sensitive security event payload persisted to PostgreSQL and JSON logs."""

    event_category: str
    severity: SecuritySeverity
    policy_id: str
    reason_code: str
    action_outcome: str
    request_id: str | None = None
    agent_run_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    actor_user_id: uuid.UUID | None = None
    route_path: str | None = None
    duration_ms: int = 0


class SecurityEventRead(BaseModel):
    """Safe API schema for administrator security visibility views."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_id: str
    request_id: str | None = None
    agent_run_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    actor_user_id: uuid.UUID | None = None
    event_category: str
    severity: str
    policy_id: str
    reason_code: str
    action_outcome: str
    route_path: str | None = None
    duration_ms: int
    created_at: datetime


class SecuritySummaryResponse(BaseModel):
    """Aggregated safe security metrics for admin overview panels."""

    total_events_24h: int
    blocked_requests_24h: int
    rate_limit_events_24h: int
    ai_runtime_status: str
    category_counts: dict[str, int] = Field(default_factory=dict)
    recent_events: list[SecurityEventRead] = Field(default_factory=list)


class SecurityEventListResponse(BaseModel):
    """Paginated list of sanitized security events for administrators."""

    items: list[SecurityEventRead]
    total: int
    limit: int
    offset: int
