"""AgentRun ORM model capturing safe execution telemetry without storing raw CoT/prompts."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.tool_execution import ToolExecution
    from app.models.user import User


class AgentRunStatus(StrEnum):
    """Lifecycle states for an agent workflow execution."""

    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    REJECTED = "rejected"


class AgentRun(Base):
    """Execution telemetry for a single LangGraph workflow invocation."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "execution_status IN ('running', 'awaiting_approval', 'completed', "
            "'failed', 'timed_out', 'rejected')",
            name="agent_run_status_valid",
        ),
        UniqueConstraint("id", "owner_user_id", name="uq_agent_runs_id_owner"),
        Index("ix_agent_runs_owner_created", "owner_user_id", "created_at"),
        Index("ix_agent_runs_owner_status", "owner_user_id", "execution_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    workflow_name: Mapped[str] = mapped_column(String(64), nullable=False)
    detected_intent: Mapped[str | None] = mapped_column(String(32), nullable=True)
    execution_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=AgentRunStatus.RUNNING.value,
    )
    requested_model: Mapped[str] = mapped_column(String(128), nullable=False)
    actual_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actual_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fallback_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 8), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    safe_error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retrieval_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    retrieval_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retrieved_candidate_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    selected_evidence_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    citation_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    answer_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    generation_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    operations_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    business_reference_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approval_requests.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    approval_wait_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    research_report_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "research_reports.id",
            name="fk_agent_runs_research_report",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
        index=True,
    )
    research_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    search_attempt_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    successful_search_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failed_search_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    research_iteration_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    research_source_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    research_citation_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_search_credits: Mapped[float | None] = mapped_column(Float, nullable=True)
    search_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    guardrail_action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    guardrail_reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    output_redacted_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    owner: Mapped[User] = relationship(back_populates="agent_runs")
    tool_executions: Mapped[list[ToolExecution]] = relationship(
        back_populates="agent_run",
        cascade="all, delete-orphan",
    )
