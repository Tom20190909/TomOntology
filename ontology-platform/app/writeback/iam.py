from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.models import (
    ApprovalRequestModel,
    AuditLogModel,
    IamAccessGrantModel,
    OutboxModel,
    ProjectionCheckpointModel,
    WritebackAttemptModel,
)

CHECKPOINT = "writeback_iam"
ADAPTER = "iam"


@dataclass(frozen=True)
class WritebackRunResult:
    processed: int
    last_outbox_id: int


@dataclass(frozen=True)
class ReconciliationResult:
    checked: int
    drift: int


def run_iam_writeback_once(db: Session, batch_size: int = 100) -> WritebackRunResult:
    checkpoint = _checkpoint(db)
    events = (
        db.execute(
            select(OutboxModel)
            .where(OutboxModel.id > checkpoint.last_outbox_id)
            .order_by(OutboxModel.id)
            .limit(batch_size)
        )
        .scalars()
        .all()
    )
    processed = 0
    last_outbox_id = checkpoint.last_outbox_id
    for event in events:
        last_outbox_id = event.id
        if event.topic == "ontology.edits.applied":
            processed += _process_event(db, event)
        checkpoint.last_outbox_id = event.id
        checkpoint.processed_count += processed
        checkpoint.updated_at = dt.datetime.now(dt.UTC)
        db.flush()
    return WritebackRunResult(processed=processed, last_outbox_id=last_outbox_id)


def _checkpoint(db: Session) -> ProjectionCheckpointModel:
    checkpoint = db.get(ProjectionCheckpointModel, CHECKPOINT)
    if checkpoint is None:
        checkpoint = ProjectionCheckpointModel(name=CHECKPOINT)
        db.add(checkpoint)
        db.flush()
    return checkpoint


def _process_event(db: Session, event: OutboxModel) -> int:
    payload = event.payload
    if payload.get("action_key") != "asset.revoke_access":
        return 0
    audit = _applied_audit_for_event(db, event)
    if audit is None:
        return 0
    edits = payload.get("edits", [])
    if not isinstance(edits, list):
        return 0
    processed = 0
    for edit in edits:
        if not isinstance(edit, dict):
            continue
        if edit.get("op") != "unlink" or edit.get("link_type") != "accessedAsset":
            continue
        from_rid = edit.get("from_rid")
        to_rid = edit.get("to_rid")
        if not isinstance(from_rid, str) or not isinstance(to_rid, str):
            continue
        _revoke_access(db, event, audit, from_rid, to_rid)
        processed += 1
    return processed


def _applied_audit_for_event(db: Session, event: OutboxModel) -> AuditLogModel | None:
    payload = event.payload
    audit_id = payload.get("audit_id")
    if not isinstance(audit_id, int):
        return None
    audit = db.get(AuditLogModel, audit_id)
    if audit is None or audit.status != "applied":
        return None
    if audit.action_key != payload.get("action_key") or audit.edits != payload.get("edits"):
        return None
    if audit.decision.get("needs_approval"):
        approval_id = payload.get("approval_id")
        if not isinstance(approval_id, int) or audit.decision.get("approval_id") != approval_id:
            return None
        approval = db.get(ApprovalRequestModel, approval_id)
        if approval is None or approval.status != "approved":
            return None
    return audit


def _attempt_exists(db: Session, idempotency_key: str) -> bool:
    return (
        db.execute(
            select(WritebackAttemptModel.id).where(WritebackAttemptModel.idempotency_key == idempotency_key).limit(1)
        ).first()
        is not None
    )


def _revoke_access(
    db: Session,
    event: OutboxModel,
    audit: AuditLogModel,
    person_rid: str,
    asset_rid: str,
) -> None:
    idempotency_key = f"{ADAPTER}:{event.id}:{person_rid}:{asset_rid}"
    if _attempt_exists(db, idempotency_key):
        return
    target = {"person_rid": person_rid, "asset_rid": asset_rid}
    grant = db.get(IamAccessGrantModel, (person_rid, asset_rid))
    if grant is None:
        _record_attempt(
            db,
            event,
            target,
            idempotency_key,
            "failed",
            {
                "error": "iam access grant not found",
                "compensation": _event_compensation(audit),
            },
        )
        return
    grant.active = False
    grant.version += 1
    grant.updated_at = dt.datetime.now(dt.UTC)
    db.flush()
    verified = db.get(IamAccessGrantModel, (person_rid, asset_rid))
    status = "verified" if verified is not None and verified.active is False else "failed"
    result: dict[str, Any] = {"active": verified.active if verified is not None else None}
    _record_attempt(db, event, target, idempotency_key, status, result)


def reconcile_iam_writeback(db: Session) -> ReconciliationResult:
    attempts = (
        db.execute(
            select(WritebackAttemptModel)
            .where(WritebackAttemptModel.adapter == ADAPTER, WritebackAttemptModel.status == "verified")
            .order_by(WritebackAttemptModel.id)
        )
        .scalars()
        .all()
    )
    drift = 0
    for attempt in attempts:
        person_rid = attempt.target.get("person_rid")
        asset_rid = attempt.target.get("asset_rid")
        if not isinstance(person_rid, str) or not isinstance(asset_rid, str):
            attempt.status = "drift"
            attempt.result = {**attempt.result, "drift": "writeback target is malformed"}
            drift += 1
            continue
        grant = db.get(IamAccessGrantModel, (person_rid, asset_rid))
        if grant is None or grant.active:
            attempt.status = "drift"
            attempt.result = {**attempt.result, "drift": "iam grant is active or missing"}
            drift += 1
            continue
        attempt.result = {**attempt.result, "reconciled": True}
    write_audit(
        db,
        actor="writeback:iam",
        action_key="writeback.iam.reconcile",
        purpose="source_reconciliation",
        decision={"adapter": ADAPTER, "checked": len(attempts), "drift": drift},
        edits=[],
        simulation={},
        status="applied" if drift == 0 else "denied",
    )
    db.flush()
    return ReconciliationResult(checked=len(attempts), drift=drift)


def _event_compensation(audit: AuditLogModel) -> dict[str, Any] | None:
    compensation = audit.decision.get("compensation")
    return compensation if isinstance(compensation, dict) else None


def _record_attempt(
    db: Session,
    event: OutboxModel,
    target: dict[str, str],
    idempotency_key: str,
    status: str,
    result: dict[str, Any],
) -> None:
    db.add(
        WritebackAttemptModel(
            adapter=ADAPTER,
            outbox_id=event.id,
            action_key=str(event.payload.get("action_key")),
            target=target,
            idempotency_key=idempotency_key,
            status=status,
            result=result,
        )
    )
    write_audit(
        db,
        actor="writeback:iam",
        action_key="writeback.iam.revoke_access",
        purpose="source_writeback",
        decision={
            "adapter": ADAPTER,
            "outbox_id": event.id,
            "source_audit_id": event.payload.get("audit_id"),
            "target": target,
            "writeback_status": status,
            "result": result,
        },
        edits=[],
        simulation={},
        status="applied" if status == "verified" else "denied",
    )
