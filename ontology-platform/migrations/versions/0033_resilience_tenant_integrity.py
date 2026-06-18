"""Harden resilience tenant integrity.

Revision ID: 0033_resilience_tenant_integrity
Revises: 0032_compliance_evidence_bundles
Create Date: 2026-06-18
"""

from __future__ import annotations

from alembic import op

revision = "0033_resilience_tenant_integrity"
down_revision = "0032_compliance_evidence_bundles"
branch_labels = None
depends_on = None


def _is_postgresql() -> bool:
    return op.get_context().dialect.name == "postgresql"


def _tenant_setting_sql(column: str) -> str:
    return f"{column} = COALESCE(NULLIF(current_setting('app.tenant_key', true), ''), '__no_tenant__')"


def _create_tenant_policy(table_name: str) -> None:
    predicate = _tenant_setting_sql("tenant_key")
    op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS {table_name}_tenant_isolation ON {table_name}")
    op.execute(
        f"""
        CREATE POLICY {table_name}_tenant_isolation ON {table_name}
          FOR ALL
          USING ({predicate})
          WITH CHECK ({predicate})
        """
    )


def _drop_tenant_policy(table_name: str) -> None:
    op.execute(f"DROP POLICY IF EXISTS {table_name}_tenant_isolation ON {table_name}")
    op.execute(f"ALTER TABLE {table_name} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    with op.batch_alter_table("deployment_site") as batch:
        batch.create_unique_constraint("uq_deployment_site_id_tenant", ["id", "tenant_key"])

    with op.batch_alter_table("deployment_health_evidence") as batch:
        batch.create_foreign_key(
            "fk_deployment_health_site_tenant",
            "deployment_site",
            ["site_id", "tenant_key"],
            ["id", "tenant_key"],
        )

    with op.batch_alter_table("deployment_recovery_plan") as batch:
        batch.create_unique_constraint("uq_deployment_recovery_plan_id_tenant", ["id", "tenant_key"])
        batch.create_foreign_key(
            "fk_recovery_plan_primary_site_tenant",
            "deployment_site",
            ["primary_site_id", "tenant_key"],
            ["id", "tenant_key"],
        )
        batch.create_foreign_key(
            "fk_recovery_plan_recovery_site_tenant",
            "deployment_site",
            ["recovery_site_id", "tenant_key"],
            ["id", "tenant_key"],
        )

    with op.batch_alter_table("deployment_recovery_run") as batch:
        batch.create_foreign_key(
            "fk_recovery_run_plan_tenant",
            "deployment_recovery_plan",
            ["plan_id", "tenant_key"],
            ["id", "tenant_key"],
        )

    if _is_postgresql():
        for table_name in (
            "deployment_site",
            "deployment_health_evidence",
            "deployment_recovery_plan",
            "deployment_recovery_run",
            "compliance_evidence_bundle",
        ):
            _create_tenant_policy(table_name)


def downgrade() -> None:
    if _is_postgresql():
        for table_name in (
            "compliance_evidence_bundle",
            "deployment_recovery_run",
            "deployment_recovery_plan",
            "deployment_health_evidence",
            "deployment_site",
        ):
            _drop_tenant_policy(table_name)

    with op.batch_alter_table("deployment_recovery_run") as batch:
        batch.drop_constraint("fk_recovery_run_plan_tenant", type_="foreignkey")

    with op.batch_alter_table("deployment_recovery_plan") as batch:
        batch.drop_constraint("fk_recovery_plan_recovery_site_tenant", type_="foreignkey")
        batch.drop_constraint("fk_recovery_plan_primary_site_tenant", type_="foreignkey")
        batch.drop_constraint("uq_deployment_recovery_plan_id_tenant", type_="unique")

    with op.batch_alter_table("deployment_health_evidence") as batch:
        batch.drop_constraint("fk_deployment_health_site_tenant", type_="foreignkey")

    with op.batch_alter_table("deployment_site") as batch:
        batch.drop_constraint("uq_deployment_site_id_tenant", type_="unique")
