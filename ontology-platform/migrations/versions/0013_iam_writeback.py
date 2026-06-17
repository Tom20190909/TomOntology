"""Add IAM writeback tables.

Revision ID: 0013_iam_writeback
Revises: 0012_approval_request
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013_iam_writeback"
down_revision = "0012_approval_request"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine[object]:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.create_table(
        "iam_access_grant",
        sa.Column("person_rid", sa.String(length=128), primary_key=True),
        sa.Column("asset_rid", sa.String(length=128), primary_key=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "writeback_attempt",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("adapter", sa.String(length=64), nullable=False),
        sa.Column("outbox_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("action_key", sa.String(length=128), nullable=False),
        sa.Column("target", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("idempotency_key", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("result", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["outbox_id"], ["outbox.id"]),
        sa.UniqueConstraint("idempotency_key", name="uq_writeback_attempt_idempotency_key"),
    )
    op.create_index("ix_writeback_attempt_outbox_id", "writeback_attempt", ["outbox_id"])
    op.create_index("ix_writeback_attempt_status", "writeback_attempt", ["status"])


def downgrade() -> None:
    op.drop_index("ix_writeback_attempt_status", table_name="writeback_attempt")
    op.drop_index("ix_writeback_attempt_outbox_id", table_name="writeback_attempt")
    op.drop_table("writeback_attempt")
    op.drop_table("iam_access_grant")
