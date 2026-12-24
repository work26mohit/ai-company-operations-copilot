"""Add Phase 6 persistent conversations, HITL approvals, audit logs, and owner-integrity FKs.

Revision ID: 0006_conversations_and_approvals
Revises: 0005_business_operations
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_conversations_and_approvals"
down_revision: str | Sequence[str] | None = "0005_business_operations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create conversations/approvals tables, audit logs, and Phase 5 composite owner FKs."""
    op.create_table(
        "conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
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
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('active', 'archived')", name="conversation_status_valid"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "owner_user_id", name="uq_conversations_id_owner"),
    )
    op.create_index(
        "ix_conversations_owner_user_id", "conversations", ["owner_user_id"], unique=False
    )
    op.create_index("ix_conversations_thread_id", "conversations", ["thread_id"], unique=True)
    op.create_index(
        "ix_conversations_owner_status_last",
        "conversations",
        ["owner_user_id", "status", "last_message_at"],
        unique=False,
    )

    op.create_table(
        "approval_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("agent_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("action_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("action_summary", sa.String(length=500), nullable=False),
        sa.Column("risk_level", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("decision_reason", sa.String(length=500), nullable=True),
        sa.Column("decided_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "execution_result_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("safe_error_message", sa.String(length=500), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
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
            "status IN ('pending', 'approved', 'executing', 'executed', "
            "'rejected', 'cancelled', 'expired', 'failed')",
            name="approval_status_valid",
        ),
        sa.CheckConstraint(
            "action_type IN ('request_refund', 'create_support_ticket')",
            name="approval_action_type_valid",
        ),
        sa.CheckConstraint(
            "risk_level IN ('low', 'medium', 'high')",
            name="approval_risk_level_valid",
        ),
        sa.CheckConstraint(
            "decided_by_user_id IS NULL OR decided_by_user_id <> owner_user_id "
            "OR status = 'cancelled'",
            name="approval_separation_of_duties",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["agent_run_id"], ["agent_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["decided_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["conversation_id", "owner_user_id"],
            ["conversations.id", "conversations.owner_user_id"],
            name="fk_approvals_conversation_owner",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_approval_requests_owner_user_id",
        "approval_requests",
        ["owner_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_approval_requests_conversation_id",
        "approval_requests",
        ["conversation_id"],
        unique=False,
    )
    op.create_index(
        "ix_approval_requests_agent_run_id",
        "approval_requests",
        ["agent_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_approval_requests_thread_id",
        "approval_requests",
        ["thread_id"],
        unique=False,
    )
    op.create_index(
        "ix_approval_requests_decided_by_user_id",
        "approval_requests",
        ["decided_by_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_approval_requests_status_created",
        "approval_requests",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_approval_requests_owner_status",
        "approval_requests",
        ["owner_user_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_approval_requests_active_thread",
        "approval_requests",
        ["thread_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'approved', 'executing')"),
    )

    op.create_table(
        "conversation_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("display_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="conversation_message_role_valid"),
        sa.CheckConstraint("sequence_number >= 1", name="conversation_message_seq_positive"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["agent_run_id"], ["agent_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["conversation_id", "owner_user_id"],
            ["conversations.id", "conversations.owner_user_id"],
            ondelete="CASCADE",
            name="fk_conv_messages_conv_owner",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id", "sequence_number", name="uq_conv_messages_conv_seq"),
    )
    op.create_index(
        "ix_conversation_messages_conversation_id",
        "conversation_messages",
        ["conversation_id"],
        unique=False,
    )
    op.create_index(
        "ix_conversation_messages_owner_user_id",
        "conversation_messages",
        ["owner_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_conversation_messages_agent_run_id",
        "conversation_messages",
        ["agent_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_conv_messages_conv_created",
        "conversation_messages",
        ["conversation_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "approval_audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("approval_request_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("previous_status", sa.String(length=32), nullable=True),
        sa.Column("new_status", sa.String(length=32), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "event_type IN ('requested', 'approved', 'rejected', 'cancelled', 'expired', "
            "'execution_started', 'executed', 'execution_failed', 'recovered')",
            name="approval_audit_event_valid",
        ),
        sa.ForeignKeyConstraint(
            ["approval_request_id"], ["approval_requests.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_approval_audit_logs_approval_request_id",
        "approval_audit_logs",
        ["approval_request_id"],
        unique=False,
    )
    op.create_index(
        "ix_approval_audit_logs_actor_user_id",
        "approval_audit_logs",
        ["actor_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_approval_audit_req_created",
        "approval_audit_logs",
        ["approval_request_id", "created_at"],
        unique=False,
    )

    # Extend agent_runs for conversations and HITL approvals.
    op.execute(
        "ALTER TABLE agent_runs "
        "DROP CONSTRAINT IF EXISTS ck_agent_runs_ck_agent_runs_agent_run_status_valid, "
        "DROP CONSTRAINT IF EXISTS ck_agent_runs_agent_run_status_valid, "
        "DROP CONSTRAINT IF EXISTS agent_run_status_valid"
    )
    op.create_check_constraint(
        op.f("ck_agent_runs_agent_run_status_valid"),
        "agent_runs",
        "execution_status IN ('running', 'awaiting_approval', 'completed', "
        "'failed', 'timed_out', 'rejected')",
    )
    op.add_column(
        "agent_runs",
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("approval_request_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column("approval_wait_ms", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_agent_runs_conversation_id"),
        "agent_runs",
        "conversations",
        ["conversation_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_agent_runs_approval_request_id"),
        "agent_runs",
        "approval_requests",
        ["approval_request_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_agent_runs_conversation_id", "agent_runs", ["conversation_id"])
    op.create_index("ix_agent_runs_approval_request_id", "agent_runs", ["approval_request_id"])

    # Phase 5 prerequisite hardening: composite owner-boundary constraints + approval provenance.
    op.create_unique_constraint(
        op.f("uq_customers_id_owner"), "customers", ["id", "owner_user_id"]
    )
    op.create_unique_constraint(op.f("uq_orders_id_owner"), "orders", ["id", "owner_user_id"])
    op.create_unique_constraint(op.f("uq_invoices_id_owner"), "invoices", ["id", "owner_user_id"])

    op.create_foreign_key(
        op.f("fk_orders_customer_owner"),
        "orders",
        "customers",
        ["customer_id", "owner_user_id"],
        ["id", "owner_user_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_invoices_order_owner"),
        "invoices",
        "orders",
        ["order_id", "owner_user_id"],
        ["id", "owner_user_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_payments_order_owner"),
        "payments",
        "orders",
        ["order_id", "owner_user_id"],
        ["id", "owner_user_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_payments_invoice_owner"),
        "payments",
        "invoices",
        ["invoice_id", "owner_user_id"],
        ["id", "owner_user_id"],
    )
    op.create_foreign_key(
        op.f("fk_support_tickets_customer_owner"),
        "support_tickets",
        "customers",
        ["customer_id", "owner_user_id"],
        ["id", "owner_user_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_support_tickets_order_owner"),
        "support_tickets",
        "orders",
        ["order_id", "owner_user_id"],
        ["id", "owner_user_id"],
    )
    op.create_foreign_key(
        op.f("fk_refunds_order_owner"),
        "refunds",
        "orders",
        ["order_id", "owner_user_id"],
        ["id", "owner_user_id"],
        ondelete="CASCADE",
    )

    op.add_column(
        "support_tickets",
        sa.Column("source_approval_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_support_tickets_source_approval"),
        "support_tickets",
        "approval_requests",
        ["source_approval_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        op.f("uq_support_tickets_source_approval_id"),
        "support_tickets",
        ["source_approval_id"],
    )

    op.add_column(
        "refunds",
        sa.Column("source_approval_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_refunds_source_approval"),
        "refunds",
        "approval_requests",
        ["source_approval_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        op.f("uq_refunds_source_approval_id"),
        "refunds",
        ["source_approval_id"],
    )


def downgrade() -> None:
    """Revert Phase 6 schema additions cleanly."""
    op.drop_constraint(op.f("uq_refunds_source_approval_id"), "refunds", type_="unique")
    op.drop_constraint(op.f("fk_refunds_source_approval"), "refunds", type_="foreignkey")
    op.drop_column("refunds", "source_approval_id")

    op.drop_constraint(
        op.f("uq_support_tickets_source_approval_id"), "support_tickets", type_="unique"
    )
    op.drop_constraint(
        op.f("fk_support_tickets_source_approval"), "support_tickets", type_="foreignkey"
    )
    op.drop_column("support_tickets", "source_approval_id")

    op.drop_constraint(op.f("fk_refunds_order_owner"), "refunds", type_="foreignkey")
    op.drop_constraint(
        op.f("fk_support_tickets_order_owner"), "support_tickets", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_support_tickets_customer_owner"), "support_tickets", type_="foreignkey"
    )
    op.drop_constraint(op.f("fk_payments_invoice_owner"), "payments", type_="foreignkey")
    op.drop_constraint(op.f("fk_payments_order_owner"), "payments", type_="foreignkey")
    op.drop_constraint(op.f("fk_invoices_order_owner"), "invoices", type_="foreignkey")
    op.drop_constraint(op.f("fk_orders_customer_owner"), "orders", type_="foreignkey")

    op.drop_constraint(op.f("uq_invoices_id_owner"), "invoices", type_="unique")
    op.drop_constraint(op.f("uq_orders_id_owner"), "orders", type_="unique")
    op.drop_constraint(op.f("uq_customers_id_owner"), "customers", type_="unique")

    op.drop_index("ix_agent_runs_approval_request_id", table_name="agent_runs")
    op.drop_index("ix_agent_runs_conversation_id", table_name="agent_runs")
    op.drop_constraint(op.f("fk_agent_runs_approval_request_id"), "agent_runs", type_="foreignkey")
    op.drop_constraint(op.f("fk_agent_runs_conversation_id"), "agent_runs", type_="foreignkey")
    op.drop_column("agent_runs", "approval_wait_ms")
    op.drop_column("agent_runs", "approval_request_id")
    op.drop_column("agent_runs", "conversation_id")
    op.drop_constraint(op.f("ck_agent_runs_agent_run_status_valid"), "agent_runs", type_="check")
    op.create_check_constraint(
        op.f("ck_agent_runs_ck_agent_runs_agent_run_status_valid"),
        "agent_runs",
        "execution_status IN ('running', 'completed', 'failed', 'timed_out', 'rejected')",
    )

    op.drop_index("ix_approval_audit_req_created", table_name="approval_audit_logs")
    op.drop_index("ix_approval_audit_logs_actor_user_id", table_name="approval_audit_logs")
    op.drop_index(
        "ix_approval_audit_logs_approval_request_id",
        table_name="approval_audit_logs",
    )
    op.drop_table("approval_audit_logs")

    op.drop_index("ix_conv_messages_conv_created", table_name="conversation_messages")
    op.drop_index("ix_conversation_messages_agent_run_id", table_name="conversation_messages")
    op.drop_index("ix_conversation_messages_owner_user_id", table_name="conversation_messages")
    op.drop_index("ix_conversation_messages_conversation_id", table_name="conversation_messages")
    op.drop_table("conversation_messages")

    op.drop_index("uq_approval_requests_active_thread", table_name="approval_requests")
    op.drop_index("ix_approval_requests_owner_status", table_name="approval_requests")
    op.drop_index("ix_approval_requests_status_created", table_name="approval_requests")
    op.drop_index("ix_approval_requests_decided_by_user_id", table_name="approval_requests")
    op.drop_index("ix_approval_requests_thread_id", table_name="approval_requests")
    op.drop_index("ix_approval_requests_agent_run_id", table_name="approval_requests")
    op.drop_index("ix_approval_requests_conversation_id", table_name="approval_requests")
    op.drop_index("ix_approval_requests_owner_user_id", table_name="approval_requests")
    op.drop_table("approval_requests")

    op.drop_index("ix_conversations_owner_status_last", table_name="conversations")
    op.drop_index("ix_conversations_thread_id", table_name="conversations")
    op.drop_index("ix_conversations_owner_user_id", table_name="conversations")
    op.drop_table("conversations")
