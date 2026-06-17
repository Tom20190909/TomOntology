"""Scope object rows by tenant.

Revision ID: 0021_object_tenant_scope
Revises: 0020_tenant_package_installs
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021_object_tenant_scope"
down_revision = "0020_tenant_package_installs"
branch_labels = None
depends_on = None


def _is_postgresql() -> bool:
    return op.get_context().dialect.name == "postgresql"


def _is_sqlite() -> bool:
    return op.get_context().dialect.name == "sqlite"


def _ensure_default_tenant() -> None:
    if _is_postgresql():
        op.execute(
            """
            INSERT INTO tenant (key, display_name, status)
            VALUES ('default', 'Default Tenant', 'active')
            ON CONFLICT (key) DO NOTHING
            """
        )
    elif _is_sqlite():
        op.execute(
            """
            INSERT OR IGNORE INTO tenant (key, display_name, status)
            VALUES ('default', 'Default Tenant', 'active')
            """
        )


def upgrade() -> None:
    _ensure_default_tenant()
    op.add_column(
        "obj",
        sa.Column("tenant_key", sa.String(length=128), nullable=False, server_default="default"),
    )
    op.create_index("ix_obj_tenant_type", "obj", ["tenant_key", "type"])

    if _is_postgresql():
        op.create_foreign_key("fk_obj_tenant_key", "obj", "tenant", ["tenant_key"], ["key"])
        op.execute("DROP POLICY IF EXISTS obj_visibility ON obj")
        op.execute(
            """
            CREATE POLICY obj_visibility ON obj
              USING (
                tenant_key = COALESCE(NULLIF(current_setting('app.tenant_key', true), ''), '__no_tenant__')
                AND classification_rank(security->>'classification')
                    <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
                AND COALESCE(security->'compartments', '[]'::jsonb)
                    <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
              )
            """
        )


def downgrade() -> None:
    if _is_postgresql():
        op.execute("DROP POLICY IF EXISTS obj_visibility ON obj")
        op.execute(
            """
            CREATE POLICY obj_visibility ON obj
              USING (
                classification_rank(security->>'classification')
                    <= COALESCE(NULLIF(current_setting('app.clearance', true), '')::int, -1)
                AND COALESCE(security->'compartments', '[]'::jsonb)
                    <@ COALESCE(NULLIF(current_setting('app.compartments', true), '')::jsonb, '[]'::jsonb)
              )
            """
        )
        op.drop_constraint("fk_obj_tenant_key", "obj", type_="foreignkey")

    op.drop_index("ix_obj_tenant_type", table_name="obj")
    op.drop_column("obj", "tenant_key")
