"""Phase 6 human-in-the-loop approval request and audit trail models."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.agent_run import AgentRun
    from app.models.conversation import Conversation
    from app.models.user import User


class ApprovalStatus(StrEnum):
    """Explicit lifecycle states for a sensitive business write approval."""

    PENDING = "pending"
    APPROVED = "approved"
    EXECUTING = "executing"
    EXECUTED = "executed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    FAILED = "failed"


class ApprovalActionType(StrEnum):
    """Allowlisted Phase 6 approval-gated business mutations."""

    REQUEST_REFUND = "request_refund"
    CREATE_SUPPORT_TICKET = "create_support_ticket"


class ApprovalRiskLevel(StrEnum):
    """Risk classification displayed to approvers."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ApprovalAuditEventType(StrEnum):
    """Append-only audit trail events for approvals."""

    REQUESTED = "requested"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    EXECUTION_STARTED = "execution_started"
    EXECUTED = "executed"
    EXECUTION_FAILED = "execution_failed"
    RECOVERED = "recovered"


class ApprovalRequest(Base):
    """Authoritative approval checkpoint backing LangGraph human-in-the-loop interrupts."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'executing', 'executed', "
            "'rejected', 'cancelled', 'expired', 'failed')",
            name="approval_status_valid",
        ),
        CheckConstraint(
            "action_type IN ('request_refund', 'create_support_ticket')",
            name="approval_action_type_valid",
        ),
        CheckConstraint(
            "risk_level IN ('low', 'medium', 'high')",
            name="approval_risk_level_valid",
        ),
        CheckConstraint(
            "decided_by_user_id IS NULL OR decided_by_user_id <> owner_user_id "
            "OR status = 'cancelled'",
            name="approval_separation_of_duties",
        ),
        ForeignKeyConstraint(
            ["conversation_id", "owner_user_id"],
            ["conversations.id", "conversations.owner_user_id"],
            name="fk_approvals_conversation_owner",
        ),
        Index(
            "uq_approval_requests_active_thread",
            "thread_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'approved', 'executing')"),
        ),
        Index("ix_approval_requests_status_created", "status", "created_at"),
        Index("ix_approval_requests_owner_status", "owner_user_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agent_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    thread_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    action_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    action_summary: Mapped[str] = mapped_column(String(500), nullable=False)
    risk_level: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ApprovalRiskLevel.MEDIUM.value,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ApprovalStatus.PENDING.value,
    )
    decision_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    execution_result_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    safe_error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    owner: Mapped[User] = relationship(foreign_keys=[owner_user_id])
    decided_by: Mapped[User | None] = relationship(foreign_keys=[decided_by_user_id])
    conversation: Mapped[Conversation | None] = relationship(foreign_keys=[conversation_id])
    agent_run: Mapped[AgentRun | None] = relationship(foreign_keys=[agent_run_id])
    audit_logs: Mapped[list[ApprovalAuditLog]] = relationship(
        back_populates="approval_request",
        cascade="all, delete-orphan",
        order_by="ApprovalAuditLog.created_at.asc()",
    )


class ApprovalAuditLog(Base):
    """Append-only audit trail for approval lifecycle transitions."""

    __tablename__ = "approval_audit_logs"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('requested', 'approved', 'rejected', 'cancelled', 'expired', "
            "'execution_started', 'executed', 'execution_failed', 'recovered')",
            name="approval_audit_event_valid",
        ),
        Index("ix_approval_audit_req_created", "approval_request_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    approval_request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approval_requests.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_status: Mapped[str] = mapped_column(String(32), nullable=False)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    approval_request: Mapped[ApprovalRequest] = relationship(back_populates="audit_logs")
