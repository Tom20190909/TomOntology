"""Add deployment resilience evidence.

Revision ID: 0030_deployment_resilience_evidence
Revises: 0029_workbench_graph_projection_indexes
Create Date: 2026-06-18
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0030_deployment_resilience_evidence"
down_revision = "0029_workbench_graph_projection_indexes"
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
        "deployment_site",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("tenant_key", sa.String(length=128), sa.ForeignKey("tenant.key"), nullable=False),
        sa.Column("site_key", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=256), nullable=False),
        sa.Column("region", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("rpo_seconds", sa.Integer(), nullable=False),
        sa.Column("rto_seconds", sa.Integer(), nullable=False),
        sa.Column("metadata_json", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_key", "site_key", name="uq_deployment_site_tenant_site"),
        sa.CheckConstraint("role IN ('primary', 'secondary', 'edge', 'audit')", name="ck_deployment_site_role"),
        sa.CheckConstraint(
            "status IN ('planned', 'healthy', 'degraded', 'unreachable', 'draining')",
            name="ck_deployment_site_status",
        ),
        sa.CheckConstraint("rpo_seconds >= 0", name="ck_deployment_site_rpo_nonnegative"),
        sa.CheckConstraint("rto_seconds >= 0", name="ck_deployment_site_rto_nonnegative"),
    )
    op.create_index("ix_deployment_site_tenant_role", "deployment_site", ["tenant_key", "role"])
    op.create_index("ix_deployment_site_tenant_status", "deployment_site", ["tenant_key", "status"])

    op.create_table(
        "deployment_health_evidence",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("tenant_key", sa.String(length=128), sa.ForeignKey("tenant.key"), nullable=False),
        sa.Column("site_id", _id_type(), sa.ForeignKey("deployment_site.id"), nullable=False),
        sa.Column("site_key", sa.String(length=128), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("replication_lag_seconds", sa.Float(), nullable=False),
        sa.Column("last_restore_duration_seconds", sa.Float(), nullable=True),
        sa.Column("rpo_seconds", sa.Integer(), nullable=False),
        sa.Column("rto_seconds", sa.Integer(), nullable=False),
        sa.Column("rpo_met", sa.Boolean(), nullable=False),
        sa.Column("rto_met", sa.Boolean(), nullable=False),
        sa.Column("evidence", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("recorded_by", sa.String(length=128), nullable=False),
        sa.Column("audit_id", _id_type(), sa.ForeignKey("audit_log.id"), nullable=False),
        sa.CheckConstraint(
            "status IN ('planned', 'healthy', 'degraded', 'unreachable', 'draining')",
            name="ck_deployment_health_status",
        ),
        sa.CheckConstraint(
            "replication_lag_seconds >= 0",
            name="ck_deployment_health_replication_lag_nonnegative",
        ),
        sa.CheckConstraint(
            "last_restore_duration_seconds IS NULL OR last_restore_duration_seconds >= 0",
            name="ck_deployment_health_restore_duration_nonnegative",
        ),
    )
    op.create_index("ix_deployment_health_site_observed", "deployment_health_evidence", ["site_id", "observed_at"])
    op.create_index(
        "ix_deployment_health_tenant_observed",
        "deployment_health_evidence",
        ["tenant_key", "observed_at"],
    )
    op.create_index("ix_deployment_health_audit_id", "deployment_health_evidence", ["audit_id"])

    def pg_immutability() -> None:
        op.execute("REVOKE UPDATE, DELETE ON deployment_health_evidence FROM PUBLIC")
        op.execute(
            """
            CREATE OR REPLACE FUNCTION deployment_health_evidence_prevent_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
              RAISE EXCEPTION 'deployment health evidence is append-only';
            END;
            $$;
            """
        )
        op.execute(
            """
            CREATE TRIGGER deployment_health_evidence_no_update_delete
            BEFORE UPDATE OR DELETE ON deployment_health_evidence
            FOR EACH ROW EXECUTE FUNCTION deployment_health_evidence_prevent_mutation()
            """
        )

    _pg_only(pg_immutability)


def downgrade() -> None:
    def pg_immutability_down() -> None:
        op.execute("DROP TRIGGER IF EXISTS deployment_health_evidence_no_update_delete ON deployment_health_evidence")
        op.execute("DROP FUNCTION IF EXISTS deployment_health_evidence_prevent_mutation()")

    _pg_only(pg_immutability_down)

    op.drop_index("ix_deployment_health_audit_id", table_name="deployment_health_evidence")
    op.drop_index("ix_deployment_health_tenant_observed", table_name="deployment_health_evidence")
    op.drop_index("ix_deployment_health_site_observed", table_name="deployment_health_evidence")
    op.drop_table("deployment_health_evidence")
    op.drop_index("ix_deployment_site_tenant_status", table_name="deployment_site")
    op.drop_index("ix_deployment_site_tenant_role", table_name="deployment_site")
    op.drop_table("deployment_site")
