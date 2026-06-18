"""Force RLS for object records.

Revision ID: 0037_force_obj_rls
Revises: 0036_agent_eval_reports
Create Date: 2026-06-18
"""

from __future__ import annotations

from alembic import op

revision = "0037_force_obj_rls"
down_revision = "0036_agent_eval_reports"
branch_labels = None
depends_on = None


def _is_postgresql() -> bool:
    return op.get_context().dialect.name == "postgresql"


def upgrade() -> None:
    if _is_postgresql():
        op.execute("ALTER TABLE obj FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    if _is_postgresql():
        op.execute("ALTER TABLE obj NO FORCE ROW LEVEL SECURITY")
