"""Add workbench saved ObjectSets.

Revision ID: 0018_workbench_objectsets
Revises: 0017_approval_idempotency
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018_workbench_objectsets"
down_revision = "0017_approval_idempotency"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine[object]:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.create_table(
        "workbench_objectset",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=256), nullable=False),
        sa.Column("owner", sa.String(length=128), nullable=False),
        sa.Column("base_type", sa.String(length=128), nullable=False),
        sa.Column("pipeline", _json_type(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("shared_with", _json_type(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["base_type"], ["object_type.key"]),
        sa.UniqueConstraint("owner", "key", name="uq_workbench_objectset_owner_key"),
    )
    op.create_index("ix_workbench_objectset_owner", "workbench_objectset", ["owner"])


def downgrade() -> None:
    op.drop_index("ix_workbench_objectset_owner", table_name="workbench_objectset")
    op.drop_table("workbench_objectset")
