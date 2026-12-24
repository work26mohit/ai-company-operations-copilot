"""Add Phase 7 research_reports, research_sources, owner FKs, and AgentRun telemetry.

Revision ID: 0007_research_reports
Revises: 0006_conversations_and_approvals
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_research_reports"
down_revision: str | Sequence[str] | None = "0006_conversations_and_approvals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create research_reports, research_sources, composite owner FKs, and telemetry cols."""
    op.create_unique_constraint(
        "uq_agent_runs_id_owner",
        "agent_runs",
        ["id", "owner_user_id"],
    )

    op.create_table(
        "research_reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("agent_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=260), nullable=False),
        sa.Column("objective", sa.String(length=600), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("executive_summary", sa.Text(), nullable=False),
        sa.Column("report_content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("research_plan", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("search_attempt_count", sa.Integer(), nullable=False),
        sa.Column("successful_search_count", sa.Integer(), nullable=False),
        sa.Column("failed_search_count", sa.Integer(), nullable=False),
        sa.Column("research_iteration_count", sa.Integer(), nullable=False),
        sa.Column("source_count", sa.Integer(), nullable=False),
        sa.Column("citation_count", sa.Integer(), nullable=False),
        sa.Column("estimated_search_credits", sa.Float(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('completed', 'partial', 'insufficient_evidence', 'failed')",
            name="research_report_status_valid",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["agent_run_id"], ["agent_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["conversation_id", "owner_user_id"],
            ["conversations.id", "conversations.owner_user_id"],
            name="fk_research_reports_conv_owner",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["agent_run_id", "owner_user_id"],
            ["agent_runs.id", "agent_runs.owner_user_id"],
            name="fk_research_reports_run_owner",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "owner_user_id", name="uq_research_reports_id_owner"),
        sa.UniqueConstraint("agent_run_id", name="uq_research_reports_agent_run_id"),
    )
    op.create_index(
        "ix_research_reports_owner_user_id", "research_reports", ["owner_user_id"], unique=False
    )
    op.create_index(
        "ix_research_reports_conversation_id",
        "research_reports",
        ["conversation_id"],
        unique=False,
    )
    op.create_index(
        "ix_research_reports_agent_run_id", "research_reports", ["agent_run_id"], unique=False
    )
    op.create_index(
        "ix_research_reports_owner_created",
        "research_reports",
        ["owner_user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_research_reports_conv_created",
        "research_reports",
        ["conversation_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "research_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("research_report_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_reference", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("canonical_url", sa.String(length=2048), nullable=False),
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("content_excerpt", sa.Text(), nullable=False),
        sa.Column("provider_relevance_score", sa.Float(), nullable=True),
        sa.Column("published_at", sa.String(length=64), nullable=True),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("search_query", sa.String(length=320), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["research_report_id"],
            ["research_reports.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "research_report_id",
            "source_reference",
            name="uq_research_sources_report_ref",
        ),
        sa.UniqueConstraint(
            "research_report_id",
            "canonical_url",
            name="uq_research_sources_report_canon",
        ),
    )
    op.create_index(
        "ix_research_sources_report_id",
        "research_sources",
        ["research_report_id"],
        unique=False,
    )
    op.create_index(
        "ix_research_sources_report_created",
        "research_sources",
        ["research_report_id", "created_at"],
        unique=False,
    )

    op.add_column(
        "agent_runs",
        sa.Column("research_report_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("research_status", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("search_attempt_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("successful_search_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("failed_search_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("research_iteration_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("research_source_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("research_citation_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("estimated_search_credits", sa.Float(), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("search_duration_ms", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_agent_runs_research_report_id",
        "agent_runs",
        ["research_report_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_agent_runs_research_report",
        "agent_runs",
        "research_reports",
        ["research_report_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    """Revert Phase 7 research tables, constraints, and telemetry columns cleanly."""
    op.drop_constraint("fk_agent_runs_research_report", "agent_runs", type_="foreignkey")
    op.drop_index("ix_agent_runs_research_report_id", table_name="agent_runs")
    op.drop_column("agent_runs", "search_duration_ms")
    op.drop_column("agent_runs", "estimated_search_credits")
    op.drop_column("agent_runs", "research_citation_count")
    op.drop_column("agent_runs", "research_source_count")
    op.drop_column("agent_runs", "research_iteration_count")
    op.drop_column("agent_runs", "failed_search_count")
    op.drop_column("agent_runs", "successful_search_count")
    op.drop_column("agent_runs", "search_attempt_count")
    op.drop_column("agent_runs", "research_status")
    op.drop_column("agent_runs", "research_report_id")

    op.drop_index("ix_research_sources_report_created", table_name="research_sources")
    op.drop_index("ix_research_sources_report_id", table_name="research_sources")
    op.drop_table("research_sources")

    op.drop_index("ix_research_reports_conv_created", table_name="research_reports")
    op.drop_index("ix_research_reports_owner_created", table_name="research_reports")
    op.drop_index("ix_research_reports_agent_run_id", table_name="research_reports")
    op.drop_index("ix_research_reports_conversation_id", table_name="research_reports")
    op.drop_index("ix_research_reports_owner_user_id", table_name="research_reports")
    op.drop_table("research_reports")

    op.drop_constraint("uq_agent_runs_id_owner", "agent_runs", type_="unique")
