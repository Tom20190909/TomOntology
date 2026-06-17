"""Add mapping spec registry.

Revision ID: 0009_mapping_spec_registry
Revises: 0008_graph_link_projection
Create Date: 2026-06-17
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_mapping_spec_registry"
down_revision = "0008_graph_link_projection"
branch_labels = None
depends_on = None


def _dialect_name() -> str:
    return op.get_context().dialect.name


def _json_type() -> sa.types.TypeEngine[object]:
    if _dialect_name() == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def _pg_only(fn: Callable[[], None]) -> None:
    if _dialect_name() == "postgresql":
        fn()


def upgrade() -> None:
    op.create_table(
        "mapping_spec",
        sa.Column("mapping_hash", sa.String(length=64), primary_key=True),
        sa.Column("mapping_id", sa.String(length=128), nullable=False),
        sa.Column("source_key", sa.String(length=128), sa.ForeignKey("source_registry.key"), nullable=False),
        sa.Column("target_type", sa.String(length=128), sa.ForeignKey("object_type.key"), nullable=False),
        sa.Column("spec", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_mapping_spec_mapping_id", "mapping_spec", ["mapping_id"])
    op.create_index("ix_mapping_spec_source_key", "mapping_spec", ["source_key"])

    def pg_immutability() -> None:
        op.execute("REVOKE UPDATE, DELETE ON mapping_spec FROM PUBLIC")
        op.execute(
            """
            CREATE OR REPLACE FUNCTION mapping_spec_prevent_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
              RAISE EXCEPTION 'mapping specs are append-only';
            END;
            $$;
            """
        )
        op.execute(
            """
            CREATE TRIGGER mapping_spec_no_update_delete
            BEFORE UPDATE OR DELETE ON mapping_spec
            FOR EACH ROW EXECUTE FUNCTION mapping_spec_prevent_mutation()
            """
        )

    _pg_only(pg_immutability)


def downgrade() -> None:
    def pg_immutability_down() -> None:
        op.execute("DROP TRIGGER IF EXISTS mapping_spec_no_update_delete ON mapping_spec")
        op.execute("DROP FUNCTION IF EXISTS mapping_spec_prevent_mutation()")

    _pg_only(pg_immutability_down)

    op.drop_index("ix_mapping_spec_source_key", table_name="mapping_spec")
    op.drop_index("ix_mapping_spec_mapping_id", table_name="mapping_spec")
    op.drop_table("mapping_spec")
