"""Add entity resolution candidates.

Revision ID: 0006_er_candidates
Revises: 0005_raw_quality_decisions
Create Date: 2026-06-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_er_candidates"
down_revision = "0005_raw_quality_decisions"
branch_labels = None
depends_on = None


def _dialect_name() -> str:
    return op.get_context().dialect.name


def _json_type() -> sa.types.TypeEngine[object]:
    if _dialect_name() == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def _id_type() -> sa.types.TypeEngine[object]:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "entity_resolution_candidate",
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("object_type", sa.String(length=128), sa.ForeignKey("object_type.key"), nullable=False),
        sa.Column("left_rid", sa.String(length=128), sa.ForeignKey("obj.rid"), nullable=False),
        sa.Column("right_rid", sa.String(length=128), sa.ForeignKey("obj.rid"), nullable=False),
        sa.Column("match_kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("reason", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("match_version", sa.String(length=128), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("left_rid", "right_rid", "match_version", name="uq_er_candidate_pair_version"),
        sa.CheckConstraint("left_rid <> right_rid", name="ck_er_candidate_distinct_rids"),
        sa.CheckConstraint("confidence > 0 AND confidence < 1", name="ck_er_candidate_confidence_range"),
        sa.CheckConstraint("match_kind IN ('weak')", name="ck_er_candidate_match_kind"),
        sa.CheckConstraint("status IN ('pending', 'accepted')", name="ck_er_candidate_status"),
    )
    op.create_index(
        "ix_er_candidate_status_created_at",
        "entity_resolution_candidate",
        ["status", "created_at"],
    )
    op.create_index("ix_er_candidate_left_rid", "entity_resolution_candidate", ["left_rid"])
    op.create_index("ix_er_candidate_right_rid", "entity_resolution_candidate", ["right_rid"])


def downgrade() -> None:
    op.drop_index("ix_er_candidate_right_rid", table_name="entity_resolution_candidate")
    op.drop_index("ix_er_candidate_left_rid", table_name="entity_resolution_candidate")
    op.drop_index("ix_er_candidate_status_created_at", table_name="entity_resolution_candidate")
    op.drop_table("entity_resolution_candidate")
