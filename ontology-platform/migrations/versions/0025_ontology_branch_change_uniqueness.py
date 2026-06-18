"""Constrain duplicate ontology branch schema changes.

Revision ID: 0025_ontology_branch_change_uniqueness
Revises: 0024_ontology_branch_changes
Create Date: 2026-06-18
"""

from __future__ import annotations

from alembic import op

revision = "0025_ontology_branch_change_uniqueness"
down_revision = "0024_ontology_branch_changes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("ontology_schema_change") as batch_op:
        batch_op.create_unique_constraint(
            "uq_ontology_schema_change_unique_status",
            ["branch_id", "change_type", "target_type", "property_key", "status"],
        )


def downgrade() -> None:
    with op.batch_alter_table("ontology_schema_change") as batch_op:
        batch_op.drop_constraint(
            "uq_ontology_schema_change_unique_status",
            type_="unique",
        )
