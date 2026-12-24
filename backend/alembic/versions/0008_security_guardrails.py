"""Add Phase 8 security_events table and AgentRun guardrail telemetry columns.

Revision ID: 0008_security_guardrails
Revises: 0007_research_reports
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_security_guardrails"
down_revision: str | Sequence[str] | None = "0007_research_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create security_events audit table and add guardrail columns to agent_runs."""
    op.create_table(
        "security_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("agent_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("event_category", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("policy_id", sa.String(length=64), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("action_outcome", sa.String(length=32), nullable=False),
        sa.Column("route_path", sa.String(length=128), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent_runs.id"],
            name=op.f("fk_security_events_agent_run_id_agent_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_security_events_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_events")),
        sa.UniqueConstraint("event_id", name=op.f("uq_security_events_event_id")),
    )
    op.create_index(
        op.f("ix_security_events_request_id"),
        "security_events",
        ["request_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_security_events_agent_run_id"),
        "security_events",
        ["agent_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_security_events_user_id"),
        "security_events",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_security_events_created_at"),
        "security_events",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_security_events_category_created",
        "security_events",
        ["event_category", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_security_events_user_created",
        "security_events",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_security_events_outcome_created",
        "security_events",
        ["action_outcome", "created_at"],
        unique=False,
    )

    op.add_column("agent_runs", sa.Column("guardrail_action", sa.String(length=32), nullable=True))
    op.add_column(
        "agent_runs",
        sa.Column("guardrail_reason_code", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("output_redacted_count", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    """Drop Phase 8 security telemetry columns and security_events table."""
    op.drop_column("agent_runs", "output_redacted_count")
    op.drop_column("agent_runs", "guardrail_reason_code")
    op.drop_column("agent_runs", "guardrail_action")
    op.drop_index("ix_security_events_outcome_created", table_name="security_events")
    op.drop_index("ix_security_events_user_created", table_name="security_events")
    op.drop_index("ix_security_events_category_created", table_name="security_events")
    op.drop_index(op.f("ix_security_events_created_at"), table_name="security_events")
    op.drop_index(op.f("ix_security_events_user_id"), table_name="security_events")
    op.drop_index(op.f("ix_security_events_agent_run_id"), table_name="security_events")
    op.drop_index(op.f("ix_security_events_request_id"), table_name="security_events")
    op.drop_table("security_events")
