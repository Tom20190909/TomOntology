"""Immutable audit writer (V3 ch.5.4). One row per Action invocation."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import AuditLogModel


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
) -> AuditLogModel:
    row = AuditLogModel(
        actor=actor,
        action_key=action_key,
        purpose=purpose,
        decision=decision,
        edits=edits,
        simulation=simulation,
        status=status,
    )
    db.add(row)
    db.flush()  # assign id without committing the surrounding transaction
    return row
