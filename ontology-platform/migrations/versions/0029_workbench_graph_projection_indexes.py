"""Add workbench graph projection indexes.

Revision ID: 0029_workbench_graph_projection_indexes
Revises: 0028_graph_traversal_scale_indexes
Create Date: 2026-06-18
"""

from __future__ import annotations

from alembic import op

revision = "0029_workbench_graph_projection_indexes"
down_revision = "0028_graph_traversal_scale_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_graph_link_projection_tenant_from_deleted",
        "graph_link_projection",
        ["tenant_key", "from_rid", "deleted"],
    )
    op.create_index(
        "ix_graph_link_projection_tenant_to_deleted",
        "graph_link_projection",
        ["tenant_key", "to_rid", "deleted"],
    )


def downgrade() -> None:
    op.drop_index("ix_graph_link_projection_tenant_to_deleted", table_name="graph_link_projection")
    op.drop_index("ix_graph_link_projection_tenant_from_deleted", table_name="graph_link_projection")
