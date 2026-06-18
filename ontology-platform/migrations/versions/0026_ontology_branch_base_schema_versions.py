"""Record ontology branch base schema versions.

Revision ID: 0026_branch_base_versions
Revises: 0025_branch_change_unique
Create Date: 2026-06-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0026_branch_base_versions"
down_revision = "0025_branch_change_unique"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ontology_branch",
        sa.Column("base_schema_versions", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
    )


def downgrade() -> None:
    op.drop_column("ontology_branch", "base_schema_versions")
