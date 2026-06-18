"""Add ontology branch schema change proposals.

Revision ID: 0024_ontology_branch_changes
Revises: 0023_projection_tenant_scope
Create Date: 2026-06-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0024_ontology_branch_changes"
down_revision = "0023_projection_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ontology_branch",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("tenant_key", sa.String(length=128), nullable=False),
        sa.Column("package_name", sa.Text(), nullable=False),
        sa.Column("branch", sa.String(length=128), nullable=False),
        sa.Column("base_branch", sa.String(length=128), nullable=False, server_default="main"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="open"),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["tenant_key"], ["tenant.key"]),
        sa.ForeignKeyConstraint(["package_name"], ["ontology_package.name"]),
        sa.UniqueConstraint("tenant_key", "package_name", "branch", name="uq_ontology_branch_tenant_package_branch"),
    )
    op.create_index("ix_ontology_branch_tenant_package", "ontology_branch", ["tenant_key", "package_name"])
    op.create_table(
        "ontology_schema_change",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("branch_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("change_type", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=128), nullable=False),
        sa.Column("property_key", sa.String(length=128), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("phase", sa.String(length=32), nullable=False),
        sa.Column("impact", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="proposed"),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "phase IN ('expand', 'migrate', 'contract')",
            name="ck_ontology_schema_change_phase",
        ),
        sa.CheckConstraint(
            "status IN ('proposed', 'merged', 'rejected')",
            name="ck_ontology_schema_change_status",
        ),
        sa.ForeignKeyConstraint(["branch_id"], ["ontology_branch.id"]),
    )
    op.create_index("ix_ontology_schema_change_branch", "ontology_schema_change", ["branch_id"])


def downgrade() -> None:
    op.drop_index("ix_ontology_schema_change_branch", table_name="ontology_schema_change")
    op.drop_table("ontology_schema_change")
    op.drop_index("ix_ontology_branch_tenant_package", table_name="ontology_branch")
    op.drop_table("ontology_branch")
