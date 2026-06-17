"""Add tenant membership roles.

Revision ID: 0022_tenant_membership
Revises: 0021_object_tenant_scope
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0022_tenant_membership"
down_revision = "0021_object_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant_membership",
        sa.Column("tenant_key", sa.String(length=128), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("roles", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("json_array_length(roles) > 0", name="ck_tenant_membership_roles_nonempty"),
        sa.ForeignKeyConstraint(["tenant_key"], ["tenant.key"]),
        sa.PrimaryKeyConstraint("tenant_key", "actor_id"),
    )
    op.create_index("ix_tenant_membership_actor", "tenant_membership", ["actor_id"])


def downgrade() -> None:
    op.drop_index("ix_tenant_membership_actor", table_name="tenant_membership")
    op.drop_table("tenant_membership")
