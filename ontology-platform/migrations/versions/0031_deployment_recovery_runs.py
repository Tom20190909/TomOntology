"""Add deployment recovery run evidence.

Revision ID: 0031_deployment_recovery_runs
Revises: 0030_deployment_resilience_evidence
Create Date: 2026-06-18
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0031_deployment_recovery_runs"
down_revision = "0030_deployment_resilience_evidence"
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
        "deployment_recovery_plan",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("tenant_key", sa.String(length=128), sa.ForeignKey("tenant.key"), nullable=False),
        sa.Column("plan_key", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=256), nullable=False),
        sa.Column("primary_site_id", _id_type(), sa.ForeignKey("deployment_site.id"), nullable=False),
        sa.Column("primary_site_key", sa.String(length=128), nullable=False),
        sa.Column("recovery_site_id", _id_type(), sa.ForeignKey("deployment_site.id"), nullable=False),
        sa.Column("recovery_site_key", sa.String(length=128), nullable=False),
        sa.Column("rpo_seconds", sa.Integer(), nullable=False),
        sa.Column("rto_seconds", sa.Integer(), nullable=False),
        sa.Column("runbook", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_key", "plan_key", name="uq_deployment_recovery_plan_tenant_plan"),
        sa.CheckConstraint("primary_site_id <> recovery_site_id", name="ck_recovery_plan_distinct_sites"),
        sa.CheckConstraint("status IN ('active', 'retired')", name="ck_deployment_recovery_plan_status"),
        sa.CheckConstraint("rpo_seconds >= 0", name="ck_deployment_recovery_plan_rpo_nonnegative"),
        sa.CheckConstraint("rto_seconds >= 0", name="ck_deployment_recovery_plan_rto_nonnegative"),
    )
    op.create_index(
        "ix_deployment_recovery_plan_tenant_status",
        "deployment_recovery_plan",
        ["tenant_key", "status"],
    )

    op.create_table(
        "deployment_recovery_run",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("tenant_key", sa.String(length=128), sa.ForeignKey("tenant.key"), nullable=False),
        sa.Column("plan_id", _id_type(), sa.ForeignKey("deployment_recovery_plan.id"), nullable=False),
        sa.Column("plan_key", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("backup_lag_seconds", sa.Float(), nullable=False),
        sa.Column("restore_duration_seconds", sa.Float(), nullable=False),
        sa.Column("rpo_seconds", sa.Integer(), nullable=False),
        sa.Column("rto_seconds", sa.Integer(), nullable=False),
        sa.Column("rpo_met", sa.Boolean(), nullable=False),
        sa.Column("rto_met", sa.Boolean(), nullable=False),
        sa.Column("evidence", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("recorded_by", sa.String(length=128), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("audit_id", _id_type(), sa.ForeignKey("audit_log.id"), nullable=False),
        sa.CheckConstraint("status IN ('passed', 'failed', 'partial')", name="ck_deployment_recovery_run_status"),
        sa.CheckConstraint(
            "backup_lag_seconds >= 0",
            name="ck_deployment_recovery_run_backup_lag_nonnegative",
        ),
        sa.CheckConstraint(
            "restore_duration_seconds >= 0",
            name="ck_deployment_recovery_run_restore_nonnegative",
        ),
    )
    op.create_index(
        "ix_deployment_recovery_run_plan_recorded",
        "deployment_recovery_run",
        ["plan_id", "recorded_at"],
    )
    op.create_index(
        "ix_deployment_recovery_run_tenant_recorded",
        "deployment_recovery_run",
        ["tenant_key", "recorded_at"],
    )
    op.create_index("ix_deployment_recovery_run_audit_id", "deployment_recovery_run", ["audit_id"])

    def pg_immutability() -> None:
        op.execute("REVOKE UPDATE, DELETE ON deployment_recovery_run FROM PUBLIC")
        op.execute(
            """
            CREATE OR REPLACE FUNCTION deployment_recovery_run_prevent_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
              RAISE EXCEPTION 'deployment recovery run evidence is append-only';
            END;
            $$;
            """
        )
        op.execute(
            """
            CREATE TRIGGER deployment_recovery_run_no_update_delete
            BEFORE UPDATE OR DELETE ON deployment_recovery_run
            FOR EACH ROW EXECUTE FUNCTION deployment_recovery_run_prevent_mutation()
            """
        )

    _pg_only(pg_immutability)


def downgrade() -> None:
    def pg_immutability_down() -> None:
        op.execute("DROP TRIGGER IF EXISTS deployment_recovery_run_no_update_delete ON deployment_recovery_run")
        op.execute("DROP FUNCTION IF EXISTS deployment_recovery_run_prevent_mutation()")

    _pg_only(pg_immutability_down)

    op.drop_index("ix_deployment_recovery_run_audit_id", table_name="deployment_recovery_run")
    op.drop_index("ix_deployment_recovery_run_tenant_recorded", table_name="deployment_recovery_run")
    op.drop_index("ix_deployment_recovery_run_plan_recorded", table_name="deployment_recovery_run")
    op.drop_table("deployment_recovery_run")
    op.drop_index("ix_deployment_recovery_plan_tenant_status", table_name="deployment_recovery_plan")
    op.drop_table("deployment_recovery_plan")
