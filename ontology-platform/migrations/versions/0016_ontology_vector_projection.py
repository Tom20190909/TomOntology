"""Add ontology vector projection for AI retrieval.

Revision ID: 0016_ontology_vector_projection
Revises: 0015_agent_tool_binding
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016_ontology_vector_projection"
down_revision = "0015_agent_tool_binding"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine[object]:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.create_table(
        "ontology_vector_projection",
        sa.Column("rid", sa.String(length=128), primary_key=True),
        sa.Column("type", sa.String(length=128), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", _json_type(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("schema", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("content", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("property_classifications", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("security_tokens", _json_type(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("security_token_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("security", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("provenance", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("projected_outbox_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("projected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["rid"], ["obj.rid"]),
        sa.ForeignKeyConstraint(["projected_outbox_id"], ["outbox.id"]),
    )
    op.create_index("ix_ontology_vector_projection_type", "ontology_vector_projection", ["type"])
    op.create_index(
        "ix_ontology_vector_projection_projected_outbox_id",
        "ontology_vector_projection",
        ["projected_outbox_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_ontology_vector_projection_projected_outbox_id", table_name="ontology_vector_projection")
    op.drop_index("ix_ontology_vector_projection_type", table_name="ontology_vector_projection")
    op.drop_table("ontology_vector_projection")
