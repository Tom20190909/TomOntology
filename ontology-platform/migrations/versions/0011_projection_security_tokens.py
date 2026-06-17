"""Add projection security tokens.

Revision ID: 0011_projection_security_tokens
Revises: 0010_projection_property_classifications
Create Date: 2026-06-17
"""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011_projection_security_tokens"
down_revision = "0010_projection_property_classifications"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine[object]:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def _parse_security(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        parsed = json.loads(value)
    else:
        parsed = value
    if not isinstance(parsed, dict):
        raise ValueError("projection security must be an object")
    return parsed


def _security_tokens(security_value: Any) -> list[str]:
    security = _parse_security(security_value)
    classification = str(security.get("classification", "internal"))
    compartments = security.get("compartments", [])
    if not isinstance(compartments, list):
        raise ValueError("security compartments must be a list")
    tokens = [f"classification:{classification}"]
    tokens.extend(f"compartment:{compartment}" for compartment in sorted({str(item) for item in compartments}))
    return tokens


def upgrade() -> None:
    op.add_column(
        "object_search_projection",
        sa.Column("security_tokens", _json_type(), nullable=False, server_default=sa.text("'[]'")),
    )
    op.add_column(
        "object_search_projection",
        sa.Column("security_token_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    if op.get_context().as_sql:
        return

    bind = op.get_bind()
    dialect_name = op.get_context().dialect.name
    projection_rows = bind.execute(sa.text("SELECT rid, security FROM object_search_projection")).mappings().all()
    for row in projection_rows:
        tokens = _security_tokens(row["security"])
        if dialect_name == "postgresql":
            statement = sa.text(
                """
                UPDATE object_search_projection
                SET security_tokens = CAST(:security_tokens AS jsonb),
                    security_token_count = :security_token_count
                WHERE rid = :rid
                """
            )
        else:
            statement = sa.text(
                """
                UPDATE object_search_projection
                SET security_tokens = :security_tokens,
                    security_token_count = :security_token_count
                WHERE rid = :rid
                """
            )
        bind.execute(
            statement,
            {
                "security_tokens": json.dumps(tokens),
                "security_token_count": len(tokens),
                "rid": row["rid"],
            },
        )


def downgrade() -> None:
    op.drop_column("object_search_projection", "security_token_count")
    op.drop_column("object_search_projection", "security_tokens")
