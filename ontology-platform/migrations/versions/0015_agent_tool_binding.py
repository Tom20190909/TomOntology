"""Add AgentToolBinding registry.

Revision ID: 0015_agent_tool_binding
Revises: 0014_alert_subscriptions
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_agent_tool_binding"
down_revision = "0014_alert_subscriptions"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine[object]:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.create_table(
        "agent_tool_binding",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("binding_type", sa.String(length=32), nullable=False),
        sa.Column("bound_to", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=256), nullable=False),
        sa.Column("description_for_llm", sa.Text(), nullable=False),
        sa.Column("input_schema", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("autonomy_tier", sa.String(length=8), nullable=False),
        sa.Column("risk_tier", sa.String(length=32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("binding_type IN ('action', 'function')", name="ck_agent_tool_binding_type"),
        sa.CheckConstraint("autonomy_tier IN ('T0', 'T1', 'T2', 'T3')", name="ck_agent_tool_binding_autonomy"),
        sa.CheckConstraint("risk_tier IN ('low', 'medium', 'high', 'critical')", name="ck_agent_tool_binding_risk"),
        sa.UniqueConstraint("binding_type", "bound_to", name="uq_agent_tool_binding_bound_to"),
    )
    op.create_index("ix_agent_tool_binding_enabled", "agent_tool_binding", ["enabled"])


def downgrade() -> None:
    op.drop_index("ix_agent_tool_binding_enabled", table_name="agent_tool_binding")
    op.drop_table("agent_tool_binding")
