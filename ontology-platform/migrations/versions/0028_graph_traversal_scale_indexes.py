"""Add graph traversal scale indexes.

Revision ID: 0028_graph_traversal_scale_indexes
Revises: 0027_er_candidate_evidence_metadata
Create Date: 2026-06-18
"""

from __future__ import annotations

from alembic import op

revision = "0028_graph_traversal_scale_indexes"
down_revision = "0027_er_candidate_evidence_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_graph_link_projection_tenant_from_type_deleted",
        "graph_link_projection",
        ["tenant_key", "from_rid", "link_type", "deleted"],
    )
    op.create_index(
        "ix_graph_link_projection_tenant_to_type_deleted",
        "graph_link_projection",
        ["tenant_key", "to_rid", "link_type", "deleted"],
    )


def downgrade() -> None:
    op.drop_index("ix_graph_link_projection_tenant_to_type_deleted", table_name="graph_link_projection")
    op.drop_index("ix_graph_link_projection_tenant_from_type_deleted", table_name="graph_link_projection")
