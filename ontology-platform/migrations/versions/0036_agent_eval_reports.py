"""Add durable agent eval reports.

Revision ID: 0036_agent_eval_reports
Revises: 0035_agent_autonomy_eval_gates
Create Date: 2026-06-18
"""

from __future__ import annotations

from collections.abc import Callable

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0036_agent_eval_reports"
down_revision = "0035_agent_autonomy_eval_gates"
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
        "agent_eval_report",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("tenant_key", sa.String(length=128), sa.ForeignKey("tenant.key"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("summary", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("cases", _json_type(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("metrics", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("report_hash", sa.String(length=64), nullable=False),
        sa.Column("evidence_hash", sa.String(length=64), nullable=False),
        sa.Column("recorded_by", sa.String(length=128), nullable=False),
        sa.Column("audit_id", _id_type(), sa.ForeignKey("audit_log.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('passed', 'failed')", name="ck_agent_eval_report_status"),
    )
    op.create_index(
        "ix_agent_eval_report_lookup",
        "agent_eval_report",
        ["tenant_key", "status", "expires_at", "created_at"],
    )
    op.create_index("ix_agent_eval_report_hash", "agent_eval_report", ["tenant_key", "report_hash"])
    op.create_index("ix_agent_eval_report_audit_id", "agent_eval_report", ["audit_id"])

    def pg_security() -> None:
        op.execute("REVOKE UPDATE, DELETE ON agent_eval_report FROM PUBLIC")
        op.execute(
            """
            CREATE OR REPLACE FUNCTION agent_eval_report_prevent_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
              RAISE EXCEPTION 'agent eval reports are append-only';
            END;
            $$;
            """
        )
        op.execute(
            """
            CREATE TRIGGER agent_eval_report_no_update_delete
            BEFORE UPDATE OR DELETE ON agent_eval_report
            FOR EACH ROW EXECUTE FUNCTION agent_eval_report_prevent_mutation()
            """
        )
        op.execute("ALTER TABLE agent_eval_report ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE agent_eval_report FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS agent_eval_report_tenant_isolation ON agent_eval_report")
        op.execute(
            """
            CREATE POLICY agent_eval_report_tenant_isolation ON agent_eval_report
              FOR ALL
              USING (
                tenant_key = COALESCE(NULLIF(current_setting('app.tenant_key', true), ''), '__no_tenant__')
              )
              WITH CHECK (
                tenant_key = COALESCE(NULLIF(current_setting('app.tenant_key', true), ''), '__no_tenant__')
              )
            """
        )

    _pg_only(pg_security)


def downgrade() -> None:
    def pg_security_down() -> None:
        op.execute("DROP POLICY IF EXISTS agent_eval_report_tenant_isolation ON agent_eval_report")
        op.execute("ALTER TABLE agent_eval_report NO FORCE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE agent_eval_report DISABLE ROW LEVEL SECURITY")
        op.execute("DROP TRIGGER IF EXISTS agent_eval_report_no_update_delete ON agent_eval_report")
        op.execute("DROP FUNCTION IF EXISTS agent_eval_report_prevent_mutation()")

    _pg_only(pg_security_down)

    op.drop_index("ix_agent_eval_report_audit_id", table_name="agent_eval_report")
    op.drop_index("ix_agent_eval_report_hash", table_name="agent_eval_report")
    op.drop_index("ix_agent_eval_report_lookup", table_name="agent_eval_report")
    op.drop_table("agent_eval_report")
