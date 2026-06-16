"""Add append-only raw quality decisions.

Revision ID: 0005_raw_quality_decisions
Revises: 0004_raw_landing
Create Date: 2026-06-16
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_raw_quality_decisions"
down_revision = "0004_raw_landing"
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
    op.create_table(
        "raw_quality_decision",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("batch_key", sa.String(length=128), sa.ForeignKey("raw_batch.key"), nullable=False),
        sa.Column("source_key", sa.String(length=128), sa.ForeignKey("source_registry.key"), nullable=False),
        sa.Column("row_id", _id_type(), sa.ForeignKey("raw_row.id"), nullable=False),
        sa.Column("row_ordinal", sa.Integer(), nullable=False),
        sa.Column("rule_version", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("failed_rules", _json_type(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("decided_by", sa.String(length=128), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("batch_key", "row_ordinal", "rule_version", name="uq_quality_decision_batch_row_version"),
        sa.ForeignKeyConstraint(
            ["batch_key", "row_ordinal"],
            ["raw_row.batch_key", "raw_row.ordinal"],
            name="fk_quality_decision_raw_row_batch_ordinal",
        ),
        sa.CheckConstraint("status IN ('clean', 'quarantined', 'rejected')", name="ck_quality_decision_status"),
    )
    op.create_index("ix_quality_decision_batch_key", "raw_quality_decision", ["batch_key"])

    def pg_immutability() -> None:
        op.execute("REVOKE UPDATE, DELETE ON raw_quality_decision FROM PUBLIC")
        op.execute(
            """
            CREATE OR REPLACE FUNCTION raw_quality_decision_prevent_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
              RAISE EXCEPTION 'raw quality decisions are append-only';
            END;
            $$;
            """
        )
        op.execute(
            """
            CREATE TRIGGER raw_quality_decision_no_update_delete
            BEFORE UPDATE OR DELETE ON raw_quality_decision
            FOR EACH ROW EXECUTE FUNCTION raw_quality_decision_prevent_mutation()
            """
        )

    _pg_only(pg_immutability)


def downgrade() -> None:
    def pg_immutability_down() -> None:
        op.execute("DROP TRIGGER IF EXISTS raw_quality_decision_no_update_delete ON raw_quality_decision")
        op.execute("DROP FUNCTION IF EXISTS raw_quality_decision_prevent_mutation()")

    _pg_only(pg_immutability_down)

    op.drop_index("ix_quality_decision_batch_key", table_name="raw_quality_decision")
    op.drop_table("raw_quality_decision")
