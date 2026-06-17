"""Add graph link projection.

Revision ID: 0008_graph_link_projection
Revises: 0007_projection_worker
Create Date: 2026-06-17
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op

revision = "0008_graph_link_projection"
down_revision = "0007_projection_worker"
branch_labels = None
depends_on = None


def _dialect_name() -> str:
    return op.get_context().dialect.name


def _id_type() -> sa.types.TypeEngine[object]:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _pg_only(fn: Callable[[], None]) -> None:
    if _dialect_name() == "postgresql":
        fn()


def upgrade() -> None:
    op.create_table(
        "graph_link_projection",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("from_rid", sa.String(length=128), sa.ForeignKey("obj.rid"), nullable=False),
        sa.Column("link_type", sa.String(length=128), nullable=False),
        sa.Column("to_rid", sa.String(length=128), sa.ForeignKey("obj.rid"), nullable=False),
        sa.Column("deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("projected_outbox_id", _id_type(), sa.ForeignKey("outbox.id"), nullable=False),
        sa.Column("projected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("from_rid", "link_type", "to_rid", name="uq_graph_link_projection_edge"),
    )
    op.create_index("ix_graph_link_projection_from_rid", "graph_link_projection", ["from_rid"])
    op.create_index("ix_graph_link_projection_to_rid", "graph_link_projection", ["to_rid"])
    op.create_index("ix_graph_link_projection_type", "graph_link_projection", ["link_type"])
    op.execute(
        """
        INSERT INTO outbox (topic, payload)
        SELECT 'projection.graph.backfill', '{"migration":"0008_graph_link_projection"}'
        WHERE EXISTS (SELECT 1 FROM obj_link)
        """
    )
    op.execute(
        """
        INSERT INTO graph_link_projection (from_rid, link_type, to_rid, deleted, projected_outbox_id)
        SELECT link_row.from_rid,
               link_row.link_type,
               link_row.to_rid,
               FALSE,
               (SELECT MAX(id) FROM outbox WHERE topic = 'projection.graph.backfill')
        FROM obj_link link_row
        JOIN obj from_obj ON from_obj.rid = link_row.from_rid
        JOIN obj to_obj ON to_obj.rid = link_row.to_rid
        JOIN link_type type_def
          ON type_def.key = link_row.link_type
         AND type_def.from_type = from_obj.type
         AND type_def.to_type = to_obj.type
        """
    )

    def pg_rls() -> None:
        op.execute("DROP POLICY IF EXISTS object_search_projection_visibility ON object_search_projection")
        op.execute(
            """
            CREATE POLICY object_search_projection_visibility ON object_search_projection
              USING (
                deleted = false
                AND classification_rank(security->>'classification')
                    <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
                AND COALESCE(security->'compartments', '[]'::jsonb)
                    <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
                AND (
                  COALESCE(NULLIF(current_setting('app.object_types', true), '')::jsonb, '[]'::jsonb) ? '*'
                  OR type IN (
                    SELECT jsonb_array_elements_text(
                      COALESCE(NULLIF(current_setting('app.object_types', true), '')::jsonb, '[]'::jsonb)
                    )
                  )
                )
              )
            """
        )
        op.execute("ALTER TABLE graph_link_projection ENABLE ROW LEVEL SECURITY")
        op.execute(
            """
            CREATE POLICY graph_link_projection_visibility ON graph_link_projection
              USING (
                graph_link_projection.deleted = false
                AND EXISTS (
                  SELECT 1 FROM obj from_obj
                  WHERE from_obj.rid = graph_link_projection.from_rid
                    AND from_obj.deleted = false
                    AND classification_rank(from_obj.security->>'classification')
                        <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
                    AND COALESCE(from_obj.security->'compartments', '[]'::jsonb)
                        <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
                    AND (
                      COALESCE(NULLIF(current_setting('app.object_types', true), '')::jsonb, '[]'::jsonb) ? '*'
                      OR from_obj.type IN (
                        SELECT jsonb_array_elements_text(
                          COALESCE(NULLIF(current_setting('app.object_types', true), '')::jsonb, '[]'::jsonb)
                        )
                      )
                    )
                )
                AND EXISTS (
                  SELECT 1 FROM obj to_obj
                  WHERE to_obj.rid = graph_link_projection.to_rid
                    AND to_obj.deleted = false
                    AND classification_rank(to_obj.security->>'classification')
                        <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
                    AND COALESCE(to_obj.security->'compartments', '[]'::jsonb)
                        <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
                    AND (
                      COALESCE(NULLIF(current_setting('app.object_types', true), '')::jsonb, '[]'::jsonb) ? '*'
                      OR to_obj.type IN (
                        SELECT jsonb_array_elements_text(
                          COALESCE(NULLIF(current_setting('app.object_types', true), '')::jsonb, '[]'::jsonb)
                        )
                      )
                    )
                )
              )
            """
        )

    _pg_only(pg_rls)


def downgrade() -> None:
    def pg_rls_down() -> None:
        op.execute("DROP POLICY IF EXISTS graph_link_projection_visibility ON graph_link_projection")
        op.execute("DROP POLICY IF EXISTS object_search_projection_visibility ON object_search_projection")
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

    _pg_only(pg_rls_down)

    op.drop_index("ix_graph_link_projection_type", table_name="graph_link_projection")
    op.drop_index("ix_graph_link_projection_to_rid", table_name="graph_link_projection")
    op.drop_index("ix_graph_link_projection_from_rid", table_name="graph_link_projection")
    op.drop_table("graph_link_projection")
