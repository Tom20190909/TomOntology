"""Add immutable raw landing tables.

Revision ID: 0004_raw_landing
Revises: 0003_source_registry
Create Date: 2026-06-16
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_raw_landing"
down_revision = "0003_source_registry"
branch_labels = None
depends_on = None


def _dialect_name() -> str:
    return op.get_context().dialect.name


def _json_type() -> sa.types.TypeEngine[object]:
    if _dialect_name() == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def _id_type() -> sa.types.TypeEngine[object]:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _pg_only(fn: Callable[[], None]) -> None:
    if _dialect_name() == "postgresql":
        fn()


def upgrade() -> None:
    json_type = _json_type()

    op.create_table(
        "raw_batch",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("source_key", sa.String(length=128), sa.ForeignKey("source_registry.key"), nullable=False),
        sa.Column("source_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="landed"),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("provenance", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('landed', 'quarantined', 'rejected')", name="ck_raw_batch_status"),
    )
    op.create_index("ix_raw_batch_source_key", "raw_batch", ["source_key"])
    op.create_index("ix_raw_batch_source_key_created_at", "raw_batch", ["source_key", "created_at"])

    op.create_table(
        "raw_row",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("batch_key", sa.String(length=128), sa.ForeignKey("raw_batch.key"), nullable=False),
        sa.Column("source_key", sa.String(length=128), sa.ForeignKey("source_registry.key"), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("data", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("provenance", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="landed"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("batch_key", "ordinal", name="uq_raw_row_batch_ordinal"),
    )
    op.create_index("ix_raw_row_batch_key", "raw_row", ["batch_key"])

    def pg_immutability() -> None:
        op.execute("REVOKE UPDATE, DELETE ON raw_batch, raw_row FROM PUBLIC")
        op.execute(
            """
            CREATE OR REPLACE FUNCTION raw_landing_prevent_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
              RAISE EXCEPTION 'raw landing is append-only';
            END;
            $$;
            """
        )
        op.execute(
            """
            CREATE TRIGGER raw_batch_no_update_delete
            BEFORE UPDATE OR DELETE ON raw_batch
            FOR EACH ROW EXECUTE FUNCTION raw_landing_prevent_mutation()
            """
        )
        op.execute(
            """
            CREATE TRIGGER raw_row_no_update_delete
            BEFORE UPDATE OR DELETE ON raw_row
            FOR EACH ROW EXECUTE FUNCTION raw_landing_prevent_mutation()
            """
        )

    _pg_only(pg_immutability)


def downgrade() -> None:
    def pg_immutability_down() -> None:
        op.execute("DROP TRIGGER IF EXISTS raw_row_no_update_delete ON raw_row")
        op.execute("DROP TRIGGER IF EXISTS raw_batch_no_update_delete ON raw_batch")
        op.execute("DROP FUNCTION IF EXISTS raw_landing_prevent_mutation()")

    _pg_only(pg_immutability_down)

    op.drop_index("ix_raw_row_batch_key", table_name="raw_row")
    op.drop_table("raw_row")
    op.drop_index("ix_raw_batch_source_key_created_at", table_name="raw_batch")
    op.drop_index("ix_raw_batch_source_key", table_name="raw_batch")
    op.drop_table("raw_batch")
