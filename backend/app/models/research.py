"""Phase 7 ResearchReport and ResearchSource ORM models with strict owner isolation."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.agent_run import AgentRun
    from app.models.user import User


class ResearchReport(Base):
    """Persisted structured multi-step research report scoped strictly to owner_user_id."""

    __tablename__ = "research_reports"
    __table_args__ = (
        CheckConstraint(
            "status IN ('completed', 'partial', 'insufficient_evidence', 'failed')",
            name="research_report_status_valid",
        ),
        UniqueConstraint("id", "owner_user_id", name="uq_research_reports_id_owner"),
        UniqueConstraint("agent_run_id", name="uq_research_reports_agent_run_id"),
        ForeignKeyConstraint(
            ["conversation_id", "owner_user_id"],
            ["conversations.id", "conversations.owner_user_id"],
            name="fk_research_reports_conv_owner",
            ondelete="SET NULL",
        ),
        ForeignKeyConstraint(
            ["agent_run_id", "owner_user_id"],
            ["agent_runs.id", "agent_runs.owner_user_id"],
            name="fk_research_reports_run_owner",
            ondelete="CASCADE",
        ),
        Index("ix_research_reports_owner_created", "owner_user_id", "created_at"),
        Index("ix_research_reports_conv_created", "conversation_id", "created_at"),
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
    agent_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agent_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(260), nullable=False)
    objective: Mapped[str] = mapped_column(String(600), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    executive_summary: Mapped[str] = mapped_column(Text, nullable=False)
    report_content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    research_plan: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    search_attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    successful_search_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_search_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    research_iteration_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    citation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_search_credits: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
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
    agent_run: Mapped[AgentRun] = relationship(foreign_keys=[agent_run_id])
    sources: Mapped[list[ResearchSource]] = relationship(
        back_populates="report",
        cascade="all, delete-orphan",
        order_by="ResearchSource.created_at",
    )


class ResearchSource(Base):
    """Deduplicated external source retrieved for a specific ResearchReport."""

    __tablename__ = "research_sources"
    __table_args__ = (
        UniqueConstraint(
            "research_report_id",
            "source_reference",
            name="uq_research_sources_report_ref",
        ),
        UniqueConstraint(
            "research_report_id",
            "canonical_url",
            name="uq_research_sources_report_canon",
        ),
        Index("ix_research_sources_report_created", "research_report_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    research_report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("research_reports.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_reference: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    canonical_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    content_excerpt: Mapped[str] = mapped_column(Text, nullable=False)
    provider_relevance_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    published_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retrieved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    search_query: Mapped[str] = mapped_column(String(320), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    report: Mapped[ResearchReport] = relationship(back_populates="sources")
