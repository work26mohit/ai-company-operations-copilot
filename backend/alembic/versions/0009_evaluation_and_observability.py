"""Add Phase 9 evaluation tables, llm_usage_events, and AgentRun trace/cost columns.

Revision ID: 0009_eval_observability
Revises: 0008_security_guardrails
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_eval_observability"
down_revision: str | Sequence[str] | None = "0008_security_guardrails"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create evaluation/observability tables and add additive columns to agent_runs."""
    op.create_table(
        "evaluation_datasets",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=False),
        sa.Column("case_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "is_synthetic",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("created_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_evaluation_datasets_created_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_datasets")),
        sa.UniqueConstraint("name", "version", name="uq_evaluation_datasets_name_version"),
    )
    op.create_index(
        "ix_evaluation_datasets_category_created",
        "evaluation_datasets",
        ["category", "created_at"],
        unique=False,
    )

    op.create_table(
        "evaluation_cases",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dataset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("case_identifier", sa.String(length=128), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("subcategory", sa.String(length=64), nullable=False),
        sa.Column("evaluation_method", sa.String(length=24), nullable=False),
        sa.Column(
            "input_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "expected_outcome",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "expected_sources",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["evaluation_datasets.id"],
            name=op.f("fk_evaluation_cases_dataset_id_evaluation_datasets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_cases")),
        sa.UniqueConstraint(
            "dataset_id",
            "case_identifier",
            name="uq_evaluation_cases_dataset_case",
        ),
    )
    op.create_index(
        "ix_evaluation_cases_dataset_category",
        "evaluation_cases",
        ["dataset_id", "category"],
        unique=False,
    )

    op.create_table(
        "evaluation_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_identifier", sa.String(length=64), nullable=False),
        sa.Column("dataset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("triggered_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("idempotency_key", sa.String(length=96), nullable=True),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("worker_owner", sa.String(length=96), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column(
            "eval_mode",
            sa.String(length=32),
            nullable=False,
            server_default="offline_deterministic",
        ),
        sa.Column(
            "data_origin",
            sa.String(length=32),
            nullable=False,
            server_default="synthetic_fixture",
        ),
        sa.Column("dataset_version", sa.String(length=32), nullable=False),
        sa.Column("code_revision", sa.String(length=64), nullable=True),
        sa.Column(
            "model_configuration",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "k_values",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "summary_metrics",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("total_cases", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("passed_cases", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_cases", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("case_pass_rate", sa.Float(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=14, scale=8), nullable=True),
        sa.Column(
            "threshold_failures",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("error_summary", sa.String(length=500), nullable=True),
        sa.Column("baseline_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column(
            "langfuse_exported",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', "
            "'threshold_failed', 'failed', 'cancelled')",
            name="ck_evaluation_runs_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["baseline_run_id"],
            ["evaluation_runs.id"],
            name=op.f("fk_evaluation_runs_baseline_run_id_evaluation_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["evaluation_datasets.id"],
            name=op.f("fk_evaluation_runs_dataset_id_evaluation_datasets"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["triggered_by_user_id"],
            ["users.id"],
            name=op.f("fk_evaluation_runs_triggered_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_runs")),
        sa.UniqueConstraint(
            "triggered_by_user_id",
            "idempotency_key",
            name="uq_evaluation_runs_user_idempotency",
        ),
        sa.UniqueConstraint("run_identifier", name=op.f("uq_evaluation_runs_run_identifier")),
    )
    op.create_index(
        op.f("ix_evaluation_runs_trace_id"),
        "evaluation_runs",
        ["trace_id"],
        unique=False,
    )
    op.create_index(
        "ix_evaluation_runs_status_created",
        "evaluation_runs",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_evaluation_runs_dataset_created",
        "evaluation_runs",
        ["dataset_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_evaluation_runs_status_lease",
        "evaluation_runs",
        ["status", "lease_expires_at"],
        unique=False,
    )

    op.create_table(
        "evaluation_results",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evaluation_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evaluation_case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("case_identifier", sa.String(length=128), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("subcategory", sa.String(length=64), nullable=False),
        sa.Column("metric_name", sa.String(length=96), nullable=False),
        sa.Column("metric_tier", sa.String(length=24), nullable=False),
        sa.Column("metric_status", sa.String(length=24), nullable=False),
        sa.Column("metric_value", sa.Float(), nullable=True),
        sa.Column("pass_fail", sa.Boolean(), nullable=True),
        sa.Column("threshold", sa.Float(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "details_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_case_id"],
            ["evaluation_cases.id"],
            name=op.f("fk_evaluation_results_evaluation_case_id_evaluation_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_run_id"],
            ["evaluation_runs.id"],
            name=op.f("fk_evaluation_results_evaluation_run_id_evaluation_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_results")),
        sa.UniqueConstraint(
            "evaluation_run_id",
            "evaluation_case_id",
            "metric_name",
            name="uq_evaluation_results_run_case_metric",
        ),
    )
    op.create_index(
        "ix_evaluation_results_run_metric",
        "evaluation_results",
        ["evaluation_run_id", "metric_name"],
        unique=False,
    )
    op.create_index(
        "ix_evaluation_results_run_status",
        "evaluation_results",
        ["evaluation_run_id", "metric_status"],
        unique=False,
    )

    op.create_table(
        "llm_usage_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.String(length=96), nullable=False),
        sa.Column("invocation_id", sa.String(length=64), nullable=False),
        sa.Column("agent_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("evaluation_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column("span_id", sa.String(length=64), nullable=True),
        sa.Column("parent_span_id", sa.String(length=64), nullable=True),
        sa.Column("call_kind", sa.String(length=24), nullable=False),
        sa.Column("operation_name", sa.String(length=128), nullable=False),
        sa.Column("primary_provider", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("repair_attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_retry", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_fallback", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column(
            "abandoned_executor_thread",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "counts_toward_totals",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("usage_source", sa.String(length=24), nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=14, scale=8), nullable=True),
        sa.Column("cost_status", sa.String(length=24), nullable=False, server_default="unknown"),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "status IN ('succeeded', 'provider_error', 'timeout', "
            "'rate_limited', 'cancelled', 'abandoned')",
            name="ck_llm_usage_events_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent_runs.id"],
            name=op.f("fk_llm_usage_events_agent_run_id_agent_runs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_run_id"],
            ["evaluation_runs.id"],
            name=op.f("fk_llm_usage_events_evaluation_run_id_evaluation_runs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_llm_usage_events_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_usage_events")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_llm_usage_events_idempotency_key")),
    )
    op.create_index(
        op.f("ix_llm_usage_events_invocation_id"),
        "llm_usage_events",
        ["invocation_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_llm_usage_events_agent_run_id"),
        "llm_usage_events",
        ["agent_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_llm_usage_events_evaluation_run_id"),
        "llm_usage_events",
        ["evaluation_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_llm_usage_events_user_id"),
        "llm_usage_events",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_llm_usage_events_request_id"),
        "llm_usage_events",
        ["request_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_llm_usage_events_trace_id"),
        "llm_usage_events",
        ["trace_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_llm_usage_events_created_at"),
        "llm_usage_events",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_llm_usage_events_provider_model_created",
        "llm_usage_events",
        ["provider", "model", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_llm_usage_events_status_created",
        "llm_usage_events",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_llm_usage_events_run_attempt",
        "llm_usage_events",
        ["agent_run_id", "attempt_number"],
        unique=False,
    )

    op.add_column("agent_runs", sa.Column("trace_id", sa.String(length=64), nullable=True))
    op.add_column(
        "agent_runs",
        sa.Column("estimated_cost_usd", sa.Numeric(precision=14, scale=8), nullable=True),
    )
    op.create_index(op.f("ix_agent_runs_trace_id"), "agent_runs", ["trace_id"], unique=False)


def downgrade() -> None:
    """Drop Phase 9 evaluation/observability tables and AgentRun additive columns."""
    op.drop_index(op.f("ix_agent_runs_trace_id"), table_name="agent_runs")
    op.drop_column("agent_runs", "estimated_cost_usd")
    op.drop_column("agent_runs", "trace_id")

    op.drop_index("ix_llm_usage_events_run_attempt", table_name="llm_usage_events")
    op.drop_index("ix_llm_usage_events_status_created", table_name="llm_usage_events")
    op.drop_index("ix_llm_usage_events_provider_model_created", table_name="llm_usage_events")
    op.drop_index(op.f("ix_llm_usage_events_created_at"), table_name="llm_usage_events")
    op.drop_index(op.f("ix_llm_usage_events_trace_id"), table_name="llm_usage_events")
    op.drop_index(op.f("ix_llm_usage_events_request_id"), table_name="llm_usage_events")
    op.drop_index(op.f("ix_llm_usage_events_user_id"), table_name="llm_usage_events")
    op.drop_index(op.f("ix_llm_usage_events_evaluation_run_id"), table_name="llm_usage_events")
    op.drop_index(op.f("ix_llm_usage_events_agent_run_id"), table_name="llm_usage_events")
    op.drop_index(op.f("ix_llm_usage_events_invocation_id"), table_name="llm_usage_events")
    op.drop_table("llm_usage_events")

    op.drop_index("ix_evaluation_results_run_status", table_name="evaluation_results")
    op.drop_index("ix_evaluation_results_run_metric", table_name="evaluation_results")
    op.drop_table("evaluation_results")

    op.drop_index("ix_evaluation_runs_status_lease", table_name="evaluation_runs")
    op.drop_index("ix_evaluation_runs_dataset_created", table_name="evaluation_runs")
    op.drop_index("ix_evaluation_runs_status_created", table_name="evaluation_runs")
    op.drop_index(op.f("ix_evaluation_runs_trace_id"), table_name="evaluation_runs")
    op.drop_table("evaluation_runs")

    op.drop_index("ix_evaluation_cases_dataset_category", table_name="evaluation_cases")
    op.drop_table("evaluation_cases")

    op.drop_index("ix_evaluation_datasets_category_created", table_name="evaluation_datasets")
    op.drop_table("evaluation_datasets")
