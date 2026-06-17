"""Add ObjectSet alert subscriptions.

Revision ID: 0014_alert_subscriptions
Revises: 0013_iam_writeback
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014_alert_subscriptions"
down_revision = "0013_iam_writeback"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine[object]:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.create_table(
        "objectset_subscription",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("display_name", sa.String(length=256), nullable=False),
        sa.Column("owner", sa.String(length=128), nullable=False),
        sa.Column("base_type", sa.String(length=128), nullable=False),
        sa.Column("pipeline", _json_type(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("actor", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_evaluated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "alert_event",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("subscription_key", sa.String(length=128), nullable=False),
        sa.Column("object_rid", sa.String(length=128), nullable=False),
        sa.Column("object_type", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("payload", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["subscription_key"], ["objectset_subscription.key"]),
        sa.ForeignKeyConstraint(["object_rid"], ["obj.rid"]),
        sa.UniqueConstraint("subscription_key", "object_rid", name="uq_alert_event_subscription_object"),
    )
    op.create_index("ix_alert_event_subscription_key", "alert_event", ["subscription_key"])
    op.create_index("ix_alert_event_status_created_at", "alert_event", ["status", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_alert_event_status_created_at", table_name="alert_event")
    op.drop_index("ix_alert_event_subscription_key", table_name="alert_event")
    op.drop_table("alert_event")
    op.drop_table("objectset_subscription")
