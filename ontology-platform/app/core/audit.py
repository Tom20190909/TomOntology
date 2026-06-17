"""Immutable audit writer (V3 ch.5.4). One row per Action invocation."""

from __future__ import annotations

import datetime as dt
import hashlib
import json

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import AuditLogModel


def _canonical_ts(value: dt.datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(dt.UTC).replace(tzinfo=None)
    return value.isoformat()


def _canonical_payload(row: AuditLogModel) -> str:
    payload = {
        "id": row.id,
        "ts": _canonical_ts(row.ts),
        "actor": row.actor,
        "is_agent": row.is_agent,
        "action_key": row.action_key,
        "purpose": row.purpose,
        "decision": row.decision,
        "edits": row.edits,
        "simulation": row.simulation,
        "status": row.status,
        "prev_hash": row.prev_hash,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _row_hash(row: AuditLogModel) -> str:
    return hashlib.sha256(_canonical_payload(row).encode()).hexdigest()


def _latest_hash(db: Session) -> str | None:
    latest = db.execute(select(AuditLogModel).order_by(AuditLogModel.id.desc()).limit(1)).scalar_one_or_none()
    return latest.row_hash if latest else None


def _lock_audit_chain(db: Session) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": 710001})


def _next_audit_id(db: Session) -> int:
    return db.execute(select(func.coalesce(func.max(AuditLogModel.id), 0) + 1)).scalar_one()


def write_audit(
    db: Session,
    *,
    actor: str,
    action_key: str,
    purpose: str | None,
    decision: dict,
    edits: list[dict],
    simulation: dict,
    status: str,
    is_agent: bool = False,
) -> AuditLogModel:
    _lock_audit_chain(db)
    audit_id = _next_audit_id(db)
    row = AuditLogModel(
        id=audit_id,
        ts=dt.datetime.now(dt.UTC),
        actor=actor,
        is_agent=is_agent,
        action_key=action_key,
        purpose=purpose,
        decision=decision,
        edits=edits,
        simulation=simulation,
        status=status,
        prev_hash=_latest_hash(db),
    )
    row.row_hash = _row_hash(row)
    db.add(row)
    db.flush()
    return row


def verify_audit_chain(db: Session) -> bool:
    expected_prev_hash: str | None = None
    rows = db.execute(select(AuditLogModel).order_by(AuditLogModel.id)).scalars().all()
    for row in rows:
        if row.prev_hash != expected_prev_hash:
            return False
        if row.row_hash != _row_hash(row):
            return False
        expected_prev_hash = row.row_hash
    return True
