"""Add approval request idempotency key.

Revision ID: 0017_approval_idempotency
Revises: 0016_ontology_vector_projection
Create Date: 2026-06-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_approval_idempotency"
down_revision = "0016_ontology_vector_projection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("approval_request", sa.Column("idempotency_key", sa.String(length=128), nullable=True))
    op.create_index(
        "uq_approval_request_pending_idempotency_key",
        "approval_request",
        ["idempotency_key"],
        unique=True,
        sqlite_where=sa.text("status = 'pending' AND idempotency_key IS NOT NULL"),
        postgresql_where=sa.text("status = 'pending' AND idempotency_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_approval_request_pending_idempotency_key", table_name="approval_request")
    op.drop_column("approval_request", "idempotency_key")
