"""Pydantic schemas for Phase 6 HITL approvals, decisions, and audit trails."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class PendingApprovalSummary(BaseModel):
    """Safe approval checkpoint summary embedded in assistant and conversation responses."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    agent_run_id: uuid.UUID | None = None
    action_type: Literal["request_refund", "create_support_ticket"]
    action_summary: str
    risk_level: Literal["low", "medium", "high"]
    status: str
    action_payload: dict[str, Any]
    expires_at: datetime
    created_at: datetime


class ApprovalAuditLogRead(BaseModel):
    """Append-only audit trail entry returned for authorized approval detail views."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    approval_request_id: uuid.UUID
    actor_user_id: uuid.UUID | None = None
    event_type: str
    previous_status: str | None = None
    new_status: str
    details: dict[str, Any] | None = None
    created_at: datetime


class ApprovalRequestRead(BaseModel):
    """Safe persisted approval request representation."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_user_id: uuid.UUID
    requester_email: str | None = None
    conversation_id: uuid.UUID | None = None
    agent_run_id: uuid.UUID | None = None
    action_type: Literal["request_refund", "create_support_ticket"]
    action_payload: dict[str, Any]
    action_summary: str
    risk_level: Literal["low", "medium", "high"]
    status: str
    decision_reason: str | None = None
    decided_by_user_id: uuid.UUID | None = None
    decided_by_email: str | None = None
    decided_at: datetime | None = None
    executed_at: datetime | None = None
    execution_result_summary: dict[str, Any] | None = None
    safe_error_message: str | None = None
    expires_at: datetime
    created_at: datetime
    updated_at: datetime


class ApprovalDetailResponse(BaseModel):
    """Detailed approval view including chronological audit events."""

    approval: ApprovalRequestRead
    audit_logs: list[ApprovalAuditLogRead] = Field(default_factory=list)


class ApprovalListResponse(BaseModel):
    """Paginated list of approval requests."""

    items: list[ApprovalRequestRead]
    total: int
    limit: int
    offset: int


class ApprovalDecisionRequest(BaseModel):
    """Admin decision or employee cancellation payload (trusted actor fields forbidden)."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=400)


class ApprovalDecisionResponse(BaseModel):
    """Outcome of approve/reject/cancel/recover workflow transition."""

    approval: ApprovalRequestRead
    resumed_response: str | None = None
    agent_run_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    execution_outcome: str | None = None
