"""ToolExecution ORM model recording safe per-tool telemetry."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.agent_run import AgentRun


class ToolExecutionStatus(StrEnum):
    """Lifecycle outcomes for a single controlled tool invocation."""

    COMPLETED = "completed"
    DENIED = "denied"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class ToolExecution(Base):
    """Safe tool execution audit telemetry linked to an AgentRun."""

    __tablename__ = "tool_executions"
    __table_args__ = (
        CheckConstraint(
            "execution_status IN ('completed', 'denied', 'failed', 'timed_out')",
            name="tool_execution_status_valid",
        ),
        Index("ix_tool_executions_run_created", "agent_run_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    agent_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agent_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    execution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    safe_error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    agent_run: Mapped[AgentRun] = relationship(back_populates="tool_executions")
