"""Scope projection rows by tenant.

Revision ID: 0023_projection_tenant_scope
Revises: 0022_tenant_membership
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0023_projection_tenant_scope"
down_revision = "0022_tenant_membership"
branch_labels = None
depends_on = None


def _is_postgresql() -> bool:
    return op.get_context().dialect.name == "postgresql"


def _tenant_setting_sql(column: str) -> str:
    return f"{column} = COALESCE(NULLIF(current_setting('app.tenant_key', true), ''), '__no_tenant__')"


def upgrade() -> None:
    for table_name in ("object_search_projection", "ontology_vector_projection", "graph_link_projection"):
        op.add_column(
            table_name,
            sa.Column("tenant_key", sa.String(length=128), nullable=False, server_default="default"),
        )
        if _is_postgresql():
            op.create_foreign_key(
                f"fk_{table_name}_tenant_key",
                table_name,
                "tenant",
                ["tenant_key"],
                ["key"],
            )

    op.execute(
        """
        UPDATE object_search_projection
        SET tenant_key = COALESCE(
          (SELECT obj.tenant_key FROM obj WHERE obj.rid = object_search_projection.rid),
          'default'
        )
        """
    )
    op.execute(
        """
        UPDATE ontology_vector_projection
        SET tenant_key = COALESCE(
          (SELECT obj.tenant_key FROM obj WHERE obj.rid = ontology_vector_projection.rid),
          'default'
        )
        """
    )
    op.execute(
        """
        UPDATE graph_link_projection
        SET tenant_key = COALESCE(
          (SELECT obj.tenant_key FROM obj WHERE obj.rid = graph_link_projection.from_rid),
          'default'
        )
        """
    )

    op.create_index(
        "ix_object_search_projection_tenant_type",
        "object_search_projection",
        ["tenant_key", "type"],
    )
    op.create_index(
        "ix_ontology_vector_projection_tenant_type",
        "ontology_vector_projection",
        ["tenant_key", "type"],
    )
    op.create_index(
        "ix_graph_link_projection_tenant_type",
        "graph_link_projection",
        ["tenant_key", "link_type"],
    )

    if _is_postgresql():
        _upgrade_pg_rls()


def _upgrade_pg_rls() -> None:
    op.execute("DROP POLICY IF EXISTS object_search_projection_visibility ON object_search_projection")
    op.execute(
        f"""
        CREATE POLICY object_search_projection_visibility ON object_search_projection
          USING (
            {_tenant_setting_sql("tenant_key")}
            AND deleted = false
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
    op.execute("DROP POLICY IF EXISTS ontology_vector_projection_visibility ON ontology_vector_projection")
    op.execute(
        f"""
        CREATE POLICY ontology_vector_projection_visibility ON ontology_vector_projection
          USING (
            {_tenant_setting_sql("tenant_key")}
            AND deleted = false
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
    op.execute("DROP POLICY IF EXISTS graph_link_projection_visibility ON graph_link_projection")
    op.execute(
        f"""
        CREATE POLICY graph_link_projection_visibility ON graph_link_projection
          USING (
            {_tenant_setting_sql("graph_link_projection.tenant_key")}
            AND graph_link_projection.deleted = false
            AND EXISTS (
              SELECT 1 FROM obj from_obj
              WHERE from_obj.rid = graph_link_projection.from_rid
                AND from_obj.tenant_key = graph_link_projection.tenant_key
                AND from_obj.deleted = false
                AND classification_rank(from_obj.security->>'classification')
                    <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
                AND COALESCE(from_obj.security->'compartments', '[]'::jsonb)
                    <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
            )
            AND EXISTS (
              SELECT 1 FROM obj to_obj
              WHERE to_obj.rid = graph_link_projection.to_rid
                AND to_obj.tenant_key = graph_link_projection.tenant_key
                AND to_obj.deleted = false
                AND classification_rank(to_obj.security->>'classification')
                    <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
                AND COALESCE(to_obj.security->'compartments', '[]'::jsonb)
                    <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
            )
          )
        """
    )


def downgrade() -> None:
    if _is_postgresql():
        op.execute("DROP POLICY IF EXISTS graph_link_projection_visibility ON graph_link_projection")
        op.execute("DROP POLICY IF EXISTS ontology_vector_projection_visibility ON ontology_vector_projection")
        op.execute("DROP POLICY IF EXISTS object_search_projection_visibility ON object_search_projection")

    op.drop_index("ix_graph_link_projection_tenant_type", table_name="graph_link_projection")
    op.drop_index("ix_ontology_vector_projection_tenant_type", table_name="ontology_vector_projection")
    op.drop_index("ix_object_search_projection_tenant_type", table_name="object_search_projection")

    for table_name in ("graph_link_projection", "ontology_vector_projection", "object_search_projection"):
        if _is_postgresql():
            op.drop_constraint(f"fk_{table_name}_tenant_key", table_name, type_="foreignkey")
        op.drop_column(table_name, "tenant_key")

    if _is_postgresql():
        _downgrade_pg_rls()


def _object_type_clause(alias: str = "type") -> str:
    return f"""
    (
      COALESCE(NULLIF(current_setting('app.object_types', true), '')::jsonb, '[]'::jsonb) ? '*'
      OR {alias} IN (
        SELECT jsonb_array_elements_text(
          COALESCE(NULLIF(current_setting('app.object_types', true), '')::jsonb, '[]'::jsonb)
        )
      )
    )
    """


def _downgrade_pg_rls() -> None:
    op.execute(
        f"""
        CREATE POLICY object_search_projection_visibility ON object_search_projection
          USING (
            deleted = false
            AND classification_rank(security->>'classification')
                <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
            AND COALESCE(security->'compartments', '[]'::jsonb)
                <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
            AND {_object_type_clause("type")}
          )
        """
    )
    op.execute(
        f"""
        CREATE POLICY ontology_vector_projection_visibility ON ontology_vector_projection
          USING (
            deleted = false
            AND classification_rank(security->>'classification')
                <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
            AND COALESCE(security->'compartments', '[]'::jsonb)
                <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
            AND {_object_type_clause("type")}
          )
        """
    )
    op.execute(
        f"""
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
                AND {_object_type_clause("from_obj.type")}
            )
            AND EXISTS (
              SELECT 1 FROM obj to_obj
              WHERE to_obj.rid = graph_link_projection.to_rid
                AND to_obj.deleted = false
                AND classification_rank(to_obj.security->>'classification')
                    <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
                AND COALESCE(to_obj.security->'compartments', '[]'::jsonb)
                    <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
                AND {_object_type_clause("to_obj.type")}
            )
          )
        """
    )
