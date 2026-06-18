"""Add compliance evidence bundles.

Revision ID: 0032_compliance_evidence_bundles
Revises: 0031_deployment_recovery_runs
Create Date: 2026-06-18
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0032_compliance_evidence_bundles"
down_revision = "0031_deployment_recovery_runs"
branch_labels = None
depends_on = None


def _dialect_name() -> str:
    return op.get_context().dialect.name


def _id_type() -> sa.types.TypeEngine[object]:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _json_type() -> sa.types.TypeEngine[object]:
    if _dialect_name() == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def _pg_only(fn: Callable[[], None]) -> None:
    if _dialect_name() == "postgresql":
        fn()


def upgrade() -> None:
    op.create_table(
        "compliance_evidence_bundle",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("tenant_key", sa.String(length=128), sa.ForeignKey("tenant.key"), nullable=False),
        sa.Column("bundle_key", sa.String(length=128), nullable=False),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("controls", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("evidence", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("generated_by", sa.String(length=128), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("audit_id", _id_type(), sa.ForeignKey("audit_log.id"), nullable=False),
        sa.UniqueConstraint("tenant_key", "bundle_key", name="uq_compliance_bundle_tenant_key"),
        sa.CheckConstraint("scope IN ('platform_resilience')", name="ck_compliance_bundle_scope"),
        sa.CheckConstraint("status IN ('passed', 'failed')", name="ck_compliance_bundle_status"),
    )
    op.create_index(
        "ix_compliance_bundle_tenant_generated",
        "compliance_evidence_bundle",
        ["tenant_key", "generated_at"],
    )
    op.create_index("ix_compliance_bundle_audit_id", "compliance_evidence_bundle", ["audit_id"])

    def pg_immutability() -> None:
        op.execute("REVOKE UPDATE, DELETE ON compliance_evidence_bundle FROM PUBLIC")
        op.execute(
            """
            CREATE OR REPLACE FUNCTION compliance_evidence_bundle_prevent_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
              RAISE EXCEPTION 'compliance evidence bundles are append-only';
            END;
            $$;
            """
        )
        op.execute(
            """
            CREATE TRIGGER compliance_evidence_bundle_no_update_delete
            BEFORE UPDATE OR DELETE ON compliance_evidence_bundle
            FOR EACH ROW EXECUTE FUNCTION compliance_evidence_bundle_prevent_mutation()
            """
        )

    _pg_only(pg_immutability)


def downgrade() -> None:
    def pg_immutability_down() -> None:
        op.execute("DROP TRIGGER IF EXISTS compliance_evidence_bundle_no_update_delete ON compliance_evidence_bundle")
        op.execute("DROP FUNCTION IF EXISTS compliance_evidence_bundle_prevent_mutation()")

    _pg_only(pg_immutability_down)

    op.drop_index("ix_compliance_bundle_audit_id", table_name="compliance_evidence_bundle")
    op.drop_index("ix_compliance_bundle_tenant_generated", table_name="compliance_evidence_bundle")
    op.drop_table("compliance_evidence_bundle")
