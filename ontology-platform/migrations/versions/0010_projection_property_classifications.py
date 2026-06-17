"""Add projection property classifications.

Revision ID: 0010_projection_property_classifications
Revises: 0009_mapping_spec_registry
Create Date: 2026-06-17
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010_projection_property_classifications"
down_revision = "0009_mapping_spec_registry"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine[object]:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.add_column(
        "object_search_projection",
        sa.Column("property_classifications", _json_type(), nullable=False, server_default=sa.text("'{}'")),
    )
    if op.get_context().as_sql:
        return

    bind = op.get_bind()
    property_rows = bind.execute(sa.text("SELECT object_type, key, classification FROM property_type")).mappings().all()
    classifications_by_type: dict[str, dict[str, str]] = {}
    for row in property_rows:
        classifications_by_type.setdefault(str(row["object_type"]), {})[str(row["key"])] = str(row["classification"])
    projection_rows = bind.execute(sa.text("SELECT rid, type FROM object_search_projection")).mappings().all()
    for row in projection_rows:
        classifications = classifications_by_type.get(str(row["type"]), {})
        if classifications:
            bind.execute(
                sa.text(
                    """
                    UPDATE object_search_projection
                    SET property_classifications = :property_classifications
                    WHERE rid = :rid
                    """
                ),
                {"property_classifications": json.dumps(classifications), "rid": row["rid"]},
            )


def downgrade() -> None:
    op.drop_column("object_search_projection", "property_classifications")
