"""Add account security flags on users and actor_user_id on security_events.

Revision ID: 0010_account_security
Revises: 0009_eval_observability
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010_account_security"
down_revision: str | Sequence[str] | None = "0009_eval_observability"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add additive must_change_password and token_version columns plus audit actor_user_id."""
    op.add_column(
        "users",
        sa.Column(
            "must_change_password",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "token_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )
    op.add_column(
        "security_events",
        sa.Column(
            "actor_user_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )
    op.create_foreign_key(
        op.f("fk_security_events_actor_user_id_users"),
        "security_events",
        "users",
        ["actor_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_security_events_actor_user_id",
        "security_events",
        ["actor_user_id"],
        unique=False,
    )


def downgrade() -> None:
    """Remove additive Phase 11 columns without modifying existing records."""
    op.drop_index("ix_security_events_actor_user_id", table_name="security_events")
    op.drop_constraint(
        op.f("fk_security_events_actor_user_id_users"),
        "security_events",
        type_="foreignkey",
    )
    op.drop_column("security_events", "actor_user_id")
    op.drop_column("users", "token_version")
    op.drop_column("users", "must_change_password")
