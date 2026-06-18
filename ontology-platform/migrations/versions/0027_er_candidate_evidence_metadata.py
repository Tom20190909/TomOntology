"""Add ER candidate evidence metadata.

Revision ID: 0027_er_candidate_evidence_metadata
Revises: 0026_ontology_branch_base_schema_versions
Create Date: 2026-06-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0027_er_candidate_evidence_metadata"
down_revision = "0026_ontology_branch_base_schema_versions"
branch_labels = None
depends_on = None


def _is_postgresql() -> bool:
    return op.get_context().dialect.name == "postgresql"


def _json_type() -> sa.types.TypeEngine[object]:
    if _is_postgresql():
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.add_column(
        "entity_resolution_candidate",
        sa.Column("relation", sa.String(length=32), nullable=False, server_default="possibly_same_as"),
    )
    op.add_column(
        "entity_resolution_candidate",
        sa.Column("features", _json_type(), nullable=False, server_default=sa.text("'{}'")),
    )
    op.add_column(
        "entity_resolution_candidate",
        sa.Column("evidence", _json_type(), nullable=False, server_default=sa.text("'{}'")),
    )
    op.add_column(
        "entity_resolution_candidate",
        sa.Column("score_band", sa.String(length=32), nullable=False, server_default="review"),
    )
    with op.batch_alter_table("entity_resolution_candidate") as batch_op:
        batch_op.create_check_constraint(
            "ck_er_candidate_relation",
            "relation IN ('same_as', 'possibly_same_as', 'conflicts_with', 'supersedes')",
        )
        batch_op.create_check_constraint(
            "ck_er_candidate_score_band",
            "score_band IN ('auto', 'review', 'reject')",
        )


def downgrade() -> None:
    with op.batch_alter_table("entity_resolution_candidate") as batch_op:
        batch_op.drop_constraint("ck_er_candidate_score_band", type_="check")
        batch_op.drop_constraint("ck_er_candidate_relation", type_="check")
    op.drop_column("entity_resolution_candidate", "score_band")
    op.drop_column("entity_resolution_candidate", "evidence")
    op.drop_column("entity_resolution_candidate", "features")
    op.drop_column("entity_resolution_candidate", "relation")
