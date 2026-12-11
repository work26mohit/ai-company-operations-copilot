"""AgentRun ORM model capturing safe execution telemetry without storing raw CoT/prompts."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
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
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    REJECTED = "rejected"


class AgentRun(Base):
    """Execution telemetry for a single LangGraph workflow invocation."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "execution_status IN ('running', 'completed', 'failed', 'timed_out', 'rejected')",
            name="agent_run_status_valid",
        ),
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
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    safe_error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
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
