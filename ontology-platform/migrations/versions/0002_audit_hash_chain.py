"""Add audit hash chain.

Revision ID: 0002_audit_hash_chain
Revises: 0001_initial
Create Date: 2026-06-16
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json

import sqlalchemy as sa
from alembic import op

revision = "0002_audit_hash_chain"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("audit_log", sa.Column("prev_hash", sa.String(length=64), nullable=True))
    op.add_column("audit_log", sa.Column("row_hash", sa.String(length=64), nullable=True))
    _backfill_hash_chain()

    if op.get_context().dialect.name == "postgresql":
        op.execute(
            """
            CREATE OR REPLACE FUNCTION audit_log_prevent_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
              RAISE EXCEPTION 'audit_log is append-only';
            END;
            $$;
            """
        )
        op.execute(
            """
            CREATE TRIGGER audit_log_no_update_delete
            BEFORE UPDATE OR DELETE ON audit_log
            FOR EACH ROW EXECUTE FUNCTION audit_log_prevent_mutation()
            """
        )


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS audit_log_no_update_delete ON audit_log")
        op.execute("DROP FUNCTION IF EXISTS audit_log_prevent_mutation()")
    op.drop_column("audit_log", "row_hash")
    op.drop_column("audit_log", "prev_hash")


def _backfill_hash_chain() -> None:
    if op.get_context().as_sql:
        return

    bind = op.get_bind()
    audit_log = sa.table(
        "audit_log",
        sa.column("id", sa.BigInteger()),
        sa.column("ts", sa.DateTime(timezone=True)),
        sa.column("actor", sa.String()),
        sa.column("is_agent", sa.Boolean()),
        sa.column("action_key", sa.String()),
        sa.column("purpose", sa.String()),
        sa.column("decision", sa.JSON()),
        sa.column("edits", sa.JSON()),
        sa.column("simulation", sa.JSON()),
        sa.column("status", sa.String()),
    )
    rows = bind.execute(sa.select(audit_log).order_by(audit_log.c.id)).mappings().all()
    prev_hash = None
    for row in rows:
        row_hash = _hash_row(row, prev_hash)
        bind.execute(
            sa.text("UPDATE audit_log SET prev_hash = :prev_hash, row_hash = :row_hash WHERE id = :id"),
            {"prev_hash": prev_hash, "row_hash": row_hash, "id": row["id"]},
        )
        prev_hash = row_hash


def _hash_row(row, prev_hash: str | None) -> str:
    ts = row["ts"]
    payload = {
        "id": row["id"],
        "ts": _canonical_ts(ts),
        "actor": row["actor"],
        "is_agent": bool(row["is_agent"]),
        "action_key": row["action_key"],
        "purpose": row["purpose"],
        "decision": row["decision"],
        "edits": row["edits"],
        "simulation": row["simulation"],
        "status": row["status"],
        "prev_hash": prev_hash,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _canonical_ts(value) -> str | None:
    if value is None:
        return None
    if hasattr(value, "tzinfo") and value.tzinfo is not None:
        value = value.astimezone(dt.UTC).replace(tzinfo=None)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)
