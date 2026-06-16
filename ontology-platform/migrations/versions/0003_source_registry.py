"""Add source registry.

Revision ID: 0003_source_registry
Revises: 0002_audit_hash_chain
Create Date: 2026-06-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_source_registry"
down_revision = "0002_audit_hash_chain"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine[object]:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.create_table(
        "source_registry",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("display_name", sa.String(length=256), nullable=False),
        sa.Column("config", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("classification", sa.String(length=32), nullable=False, server_default="internal"),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('csv', 'jdbc', 'rest')", name="ck_source_registry_kind"),
        sa.CheckConstraint(
            "classification IN ('public', 'internal', 'confidential', 'secret')",
            name="ck_source_registry_classification",
        ),
    )
    op.create_index("ix_source_registry_kind", "source_registry", ["kind"])


def downgrade() -> None:
    op.drop_index("ix_source_registry_kind", table_name="source_registry")
    op.drop_table("source_registry")
