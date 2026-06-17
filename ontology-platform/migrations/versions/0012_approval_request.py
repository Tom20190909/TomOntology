"""Add approval request table.

Revision ID: 0012_approval_request
Revises: 0011_projection_security_tokens
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012_approval_request"
down_revision = "0011_projection_security_tokens"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine[object]:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.create_table(
        "approval_request",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("action_key", sa.String(length=128), nullable=False),
        sa.Column("requested_by", sa.String(length=128), nullable=False),
        sa.Column("request_input", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("purpose", sa.String(length=128), nullable=True),
        sa.Column("simulation", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("audit_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("decided_by", sa.String(length=128), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_approval_request_status"),
        sa.ForeignKeyConstraint(["audit_id"], ["audit_log.id"]),
    )
    op.create_index("ix_approval_request_status_created_at", "approval_request", ["status", "created_at"])
    op.create_index("ix_approval_request_action_key", "approval_request", ["action_key"])


def downgrade() -> None:
    op.drop_index("ix_approval_request_action_key", table_name="approval_request")
    op.drop_index("ix_approval_request_status_created_at", table_name="approval_request")
    op.drop_table("approval_request")
