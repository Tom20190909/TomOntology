"""Add workbench comments.

Revision ID: 0019_workbench_comments
Revises: 0018_workbench_objectsets
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019_workbench_comments"
down_revision = "0018_workbench_objectsets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workbench_comment",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("alert_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("object_rid", sa.String(length=128), nullable=True),
        sa.Column("author", sa.String(length=128), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["alert_id"], ["alert_event.id"]),
        sa.ForeignKeyConstraint(["object_rid"], ["obj.rid"]),
    )
    op.create_index("ix_workbench_comment_alert_id_created_at", "workbench_comment", ["alert_id", "created_at"])
    op.create_index("ix_workbench_comment_object_rid_created_at", "workbench_comment", ["object_rid", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_workbench_comment_object_rid_created_at", table_name="workbench_comment")
    op.drop_index("ix_workbench_comment_alert_id_created_at", table_name="workbench_comment")
    op.drop_table("workbench_comment")
