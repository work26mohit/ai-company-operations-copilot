"""Add Phase 4 Knowledge Assistant telemetry columns to agent_runs.

Revision ID: 0004_knowledge_telemetry
Revises: 0003_agent_telemetry
Create Date: 2026-12-11
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0004_knowledge_telemetry"
down_revision: str | Sequence[str] | None = "0003_agent_telemetry"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add nullable Phase 4 knowledge RAG metrics to agent_runs without storing excerpts."""
    op.add_column("agent_runs", sa.Column("retrieval_mode", sa.String(length=16), nullable=True))
    op.add_column("agent_runs", sa.Column("retrieval_duration_ms", sa.Integer(), nullable=True))
    op.add_column(
        "agent_runs", sa.Column("retrieved_candidate_count", sa.Integer(), nullable=True)
    )
    op.add_column("agent_runs", sa.Column("selected_evidence_count", sa.Integer(), nullable=True))
    op.add_column("agent_runs", sa.Column("citation_count", sa.Integer(), nullable=True))
    op.add_column("agent_runs", sa.Column("answer_status", sa.String(length=32), nullable=True))
    op.add_column("agent_runs", sa.Column("generation_duration_ms", sa.Integer(), nullable=True))


def downgrade() -> None:
    """Remove Phase 4 knowledge telemetry columns from agent_runs."""
    op.drop_column("agent_runs", "generation_duration_ms")
    op.drop_column("agent_runs", "answer_status")
    op.drop_column("agent_runs", "citation_count")
    op.drop_column("agent_runs", "selected_evidence_count")
    op.drop_column("agent_runs", "retrieved_candidate_count")
    op.drop_column("agent_runs", "retrieval_duration_ms")
    op.drop_column("agent_runs", "retrieval_mode")
