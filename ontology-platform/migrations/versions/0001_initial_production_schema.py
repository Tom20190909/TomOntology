"""Initial production schema.

Revision ID: 0001_initial
Revises:
Create Date: 2026-06-16
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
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
        "ontology_package",
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("owner", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
        sa.Column("branch", sa.Text(), nullable=False, server_default="main"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "object_type",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("package", sa.Text(), sa.ForeignKey("ontology_package.name"), nullable=True),
        sa.Column("display_name", sa.String(length=256), nullable=False),
        sa.Column("definition", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("schema_ver", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_table(
        "property_type",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "object_type", sa.String(length=128), sa.ForeignKey("object_type.key", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("data_type", sa.String(length=64), nullable=False),
        sa.Column("cardinality", sa.String(length=32), nullable=False, server_default="single"),
        sa.Column("classification", sa.String(length=32), nullable=False, server_default="internal"),
        sa.Column("write_mode", sa.String(length=32), nullable=False, server_default="pipeline-backed"),
        sa.Column("derived_expr", sa.Text(), nullable=True),
        sa.Column("source_mapping", json_type, nullable=True),
        sa.UniqueConstraint("object_type", "key", name="uq_property_type_object_type_key"),
    )
    op.create_table(
        "link_type",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("from_type", sa.String(length=128), sa.ForeignKey("object_type.key"), nullable=False),
        sa.Column("to_type", sa.String(length=128), sa.ForeignKey("object_type.key"), nullable=False),
        sa.Column("cardinality", sa.String(length=32), nullable=False, server_default="many"),
        sa.Column("direction", sa.String(length=32), nullable=False, server_default="directed"),
        sa.Column("temporal", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "action_type",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("package", sa.Text(), sa.ForeignKey("ontology_package.name"), nullable=True),
        sa.Column("display_name", sa.String(length=256), nullable=False),
        sa.Column("target_type", sa.String(length=128), sa.ForeignKey("object_type.key"), nullable=False),
        sa.Column("definition", json_type, nullable=False, server_default=sa.text("'{}'")),
    )
    op.create_table(
        "policy_binding",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("subject", json_type, nullable=False),
        sa.Column("resource", json_type, nullable=False),
        sa.Column("effect", sa.String(length=32), nullable=False),
        sa.Column("condition", json_type, nullable=True),
        sa.Column("purpose", sa.String(length=128), nullable=True),
    )

    op.create_table(
        "obj",
        sa.Column("rid", sa.String(length=128), primary_key=True),
        sa.Column("type", sa.String(length=128), sa.ForeignKey("object_type.key"), nullable=False),
        sa.Column("primary_key", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("properties", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("security", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("provenance", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("valid_time", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("system_time", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "ix_obj_type_live",
        "obj",
        ["type"],
        postgresql_where=sa.text("deleted = false"),
        sqlite_where=sa.text("deleted = 0"),
    )
    op.create_index("ix_obj_properties_gin", "obj", ["properties"], postgresql_using="gin")

    op.create_table(
        "obj_link",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("from_rid", sa.String(length=128), nullable=False),
        sa.Column("link_type", sa.String(length=128), sa.ForeignKey("link_type.key"), nullable=False),
        sa.Column("to_rid", sa.String(length=128), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("from_rid", "link_type", "to_rid", name="uq_obj_link_from_type_to"),
    )
    op.create_index("ix_obj_link_from_rid_link_type", "obj_link", ["from_rid", "link_type"])
    op.create_index("ix_obj_link_to_rid_link_type", "obj_link", ["to_rid", "link_type"])

    op.create_table(
        "edit_log",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("op", sa.String(length=32), nullable=False),
        sa.Column("target_rid", sa.String(length=128), nullable=True),
        sa.Column("payload", json_type, nullable=False),
        sa.Column("action_key", sa.String(length=128), nullable=True),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "uq_edit_log_idempotency_key",
        "edit_log",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
        sqlite_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "audit_log",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("is_agent", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("action_key", sa.String(length=128), nullable=False),
        sa.Column("purpose", sa.String(length=128), nullable=True),
        sa.Column("decision", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("edits", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("simulation", json_type, nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
    )
    op.create_table(
        "outbox",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("topic", sa.String(length=256), nullable=False),
        sa.Column("payload", json_type, nullable=False),
        sa.Column("published", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    def pg_security() -> None:
        op.execute(
            """
            CREATE OR REPLACE FUNCTION classification_rank(level text)
            RETURNS integer
            LANGUAGE sql
            IMMUTABLE
            AS $$
              SELECT CASE level
                WHEN 'public' THEN 0
                WHEN 'internal' THEN 1
                WHEN 'confidential' THEN 2
                WHEN 'secret' THEN 3
                ELSE 1
              END
            $$;
            """
        )
        op.execute("ALTER TABLE obj ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE obj FORCE ROW LEVEL SECURITY")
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
        op.execute("REVOKE UPDATE, DELETE ON audit_log FROM PUBLIC")

    _pg_only(pg_security)


def downgrade() -> None:
    def pg_security_down() -> None:
        op.execute("DROP POLICY IF EXISTS obj_visibility ON obj")
        op.execute("DROP FUNCTION IF EXISTS classification_rank(text)")

    _pg_only(pg_security_down)

    op.drop_table("outbox")
    op.drop_table("audit_log")
    op.drop_index("uq_edit_log_idempotency_key", table_name="edit_log")
    op.drop_table("edit_log")
    op.drop_index("ix_obj_link_to_rid_link_type", table_name="obj_link")
    op.drop_index("ix_obj_link_from_rid_link_type", table_name="obj_link")
    op.drop_table("obj_link")
    op.drop_index("ix_obj_properties_gin", table_name="obj")
    op.drop_index("ix_obj_type_live", table_name="obj")
    op.drop_table("obj")
    op.drop_table("policy_binding")
    op.drop_table("action_type")
    op.drop_table("link_type")
    op.drop_table("property_type")
    op.drop_table("object_type")
    op.drop_table("ontology_package")
