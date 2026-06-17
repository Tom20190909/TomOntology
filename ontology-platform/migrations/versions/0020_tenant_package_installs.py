"""Add tenant package installs.

Revision ID: 0020_tenant_package_installs
Revises: 0019_workbench_comments
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020_tenant_package_installs"
down_revision = "0019_workbench_comments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("display_name", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "tenant_package_install",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("tenant_key", sa.String(length=128), nullable=False),
        sa.Column("package_name", sa.Text(), nullable=False),
        sa.Column("package_version", sa.Text(), nullable=False),
        sa.Column("installed_by", sa.String(length=128), nullable=False),
        sa.Column("installed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["tenant_key"], ["tenant.key"]),
        sa.ForeignKeyConstraint(["package_name"], ["ontology_package.name"]),
        sa.UniqueConstraint("tenant_key", "package_name", name="uq_tenant_package_install_tenant_package"),
    )
    op.create_index("ix_tenant_package_install_tenant", "tenant_package_install", ["tenant_key"])


def downgrade() -> None:
    op.drop_index("ix_tenant_package_install_tenant", table_name="tenant_package_install")
    op.drop_table("tenant_package_install")
    op.drop_table("tenant")
