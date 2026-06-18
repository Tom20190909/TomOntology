"""Add resilience evidence hashes.

Revision ID: 0034_resilience_evidence_hashes
Revises: 0033_resilience_tenant_integrity
Create Date: 2026-06-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0034_resilience_evidence_hashes"
down_revision = "0033_resilience_tenant_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "deployment_health_evidence",
        sa.Column("evidence_hash", sa.String(length=64), nullable=False, server_default=""),
    )
    op.add_column(
        "deployment_recovery_run",
        sa.Column("evidence_hash", sa.String(length=64), nullable=False, server_default=""),
    )
    op.add_column(
        "compliance_evidence_bundle",
        sa.Column("evidence_hash", sa.String(length=64), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("compliance_evidence_bundle", "evidence_hash")
    op.drop_column("deployment_recovery_run", "evidence_hash")
    op.drop_column("deployment_health_evidence", "evidence_hash")
