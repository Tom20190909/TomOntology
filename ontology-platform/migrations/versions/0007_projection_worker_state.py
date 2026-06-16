"""Add projection worker state.

Revision ID: 0007_projection_worker
Revises: 0006_er_candidates
Create Date: 2026-06-16
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_projection_worker"
down_revision = "0006_er_candidates"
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
    op.create_index("ix_outbox_published_id", "outbox", ["published", "id"])
    op.create_table(
        "projection_checkpoint",
        sa.Column("name", sa.String(length=128), primary_key=True),
        sa.Column("last_outbox_id", _id_type(), nullable=False, server_default="0"),
        sa.Column("processed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lag_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "object_search_projection",
        sa.Column("rid", sa.String(length=128), sa.ForeignKey("obj.rid"), primary_key=True),
        sa.Column("type", sa.String(length=128), nullable=False),
        sa.Column("primary_key", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("properties", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("security", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("projected_outbox_id", _id_type(), sa.ForeignKey("outbox.id"), nullable=False),
        sa.Column("projected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_object_search_projection_type", "object_search_projection", ["type"])
    op.create_index(
        "ix_object_search_projection_projected_outbox_id",
        "object_search_projection",
        ["projected_outbox_id"],
    )

    def pg_rls() -> None:
        op.execute("ALTER TABLE object_search_projection ENABLE ROW LEVEL SECURITY")
        op.execute(
            """
            CREATE POLICY object_search_projection_visibility ON object_search_projection
              USING (
                classification_rank(security->>'classification')
                    <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
                AND COALESCE(security->'compartments', '[]'::jsonb)
                    <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
              )
            """
        )

    _pg_only(pg_rls)


def downgrade() -> None:
    def pg_rls_down() -> None:
        op.execute("DROP POLICY IF EXISTS object_search_projection_visibility ON object_search_projection")

    _pg_only(pg_rls_down)

    op.drop_index("ix_object_search_projection_projected_outbox_id", table_name="object_search_projection")
    op.drop_index("ix_object_search_projection_type", table_name="object_search_projection")
    op.drop_table("object_search_projection")
    op.drop_table("projection_checkpoint")
    op.drop_index("ix_outbox_published_id", table_name="outbox")
