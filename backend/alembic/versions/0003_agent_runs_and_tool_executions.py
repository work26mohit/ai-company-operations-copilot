"""Agent execution telemetry tables (agent_runs and tool_executions).

Revision ID: 0003_agent_telemetry
Revises: 0002_documents_and_chunks
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0003_agent_telemetry"
down_revision: str | Sequence[str] | None = "0002_documents_and_chunks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create agent_runs and tool_executions tables."""
    op.create_table(
        "agent_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("workflow_name", sa.String(length=64), nullable=False),
        sa.Column("detected_intent", sa.String(length=32), nullable=True),
        sa.Column("execution_status", sa.String(length=32), nullable=False),
        sa.Column("requested_model", sa.String(length=128), nullable=False),
        sa.Column("actual_provider", sa.String(length=64), nullable=True),
        sa.Column("actual_model", sa.String(length=128), nullable=True),
        sa.Column("fallback_used", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("safe_error_category", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "execution_status IN ('running', 'completed', 'failed', 'timed_out', 'rejected')",
            name="ck_agent_runs_agent_run_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id"],
            ["users.id"],
            name="fk_agent_runs_owner_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_runs"),
    )
    op.create_index("ix_agent_runs_owner_user_id", "agent_runs", ["owner_user_id"], unique=False)
    op.create_index("ix_agent_runs_request_id", "agent_runs", ["request_id"], unique=False)
    op.create_index(
        "ix_agent_runs_owner_created",
        "agent_runs",
        ["owner_user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_agent_runs_owner_status",
        "agent_runs",
        ["owner_user_id", "execution_status"],
        unique=False,
    )

    op.create_table(
        "tool_executions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tool_name", sa.String(length=64), nullable=False),
        sa.Column("execution_status", sa.String(length=32), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("safe_error_category", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "execution_status IN ('completed', 'denied', 'failed', 'timed_out')",
            name="ck_tool_executions_tool_execution_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent_runs.id"],
            name="fk_tool_executions_agent_run_id_agent_runs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tool_executions"),
    )
    op.create_index(
        "ix_tool_executions_agent_run_id",
        "tool_executions",
        ["agent_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_tool_executions_run_created",
        "tool_executions",
        ["agent_run_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    """Drop tool_executions and agent_runs tables."""
    op.drop_index("ix_tool_executions_run_created", table_name="tool_executions")
    op.drop_index("ix_tool_executions_agent_run_id", table_name="tool_executions")
    op.drop_table("tool_executions")

    op.drop_index("ix_agent_runs_owner_status", table_name="agent_runs")
    op.drop_index("ix_agent_runs_owner_created", table_name="agent_runs")
    op.drop_index("ix_agent_runs_request_id", table_name="agent_runs")
    op.drop_index("ix_agent_runs_owner_user_id", table_name="agent_runs")
    op.drop_table("agent_runs")
