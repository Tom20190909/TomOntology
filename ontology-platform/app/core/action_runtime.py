"""Action runtime (V3 ch.3.3) — the standard chain:

invoke -> permission -> Function -> Edits -> validate -> simulate
       -> approval gate -> apply -> audit
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import edit_engine, policy
from app.core.audit import write_audit
from app.core.tracing import tracer
from app.models import ActionTypeModel, ApprovalRequestModel, AuditLogModel, ObjectModel, OutboxModel
from app.ontology.functions import ACTION_FUNCTIONS
from app.schemas import ActionInvoke, ActionResult, Actor


def _idempotency_key(action_key: str, inp: dict) -> str:
    raw = action_key + json.dumps(inp, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _input_rid_classifications(db: Session, inp: dict) -> list[str]:
    return _rid_classifications(db, _rids_in_value(inp))


def _rids_in_value(value: Any) -> set[str]:
    if isinstance(value, str) and value.startswith("ri."):
        return {value}
    if isinstance(value, dict):
        dict_rids: set[str] = set()
        for nested in value.values():
            dict_rids.update(_rids_in_value(nested))
        return dict_rids
    if isinstance(value, list):
        list_rids: set[str] = set()
        for nested in value:
            list_rids.update(_rids_in_value(nested))
        return list_rids
    return set()


def _edit_rids(edit) -> set[str]:
    rids: set[str] = set()
    for value in (edit.target_rid, edit.from_rid, edit.to_rid):
        if isinstance(value, str) and value.startswith("ri."):
            rids.add(value)
    rids.update(_rids_in_value(edit.provenance))
    if edit.op == "record_er_candidates":
        for candidate in edit.er_candidates:
            rids.update(_rids_in_value(candidate))
    if edit.op == "resolve_er_candidate":
        rids.update(_rids_in_value(edit.candidate))
    return rids


def _referenced_rids(inp: dict, edits) -> set[str]:
    rids = _rids_in_value(inp)
    for edit in edits:
        rids.update(_edit_rids(edit))
    return rids


def _rid_classifications(db: Session, rids: set[str]) -> list[str]:
    levels: list[str] = []
    for rid in sorted(rids):
        obj = db.get(ObjectModel, rid)
        if obj:
            levels.append((obj.security or {}).get("classification", "internal"))
    return levels


def _unauthorized_rids(db: Session, actor: Actor, rids: set[str]) -> list[str]:
    unauthorized: list[str] = []
    for rid in sorted(rids):
        obj = db.get(ObjectModel, rid)
        if obj is not None and (
            obj.tenant_key != actor.tenant_id or not policy.can_see_object(actor, obj.type, obj.security or {})
        ):
            unauthorized.append(rid)
    return unauthorized


def _unauthorized_edit_markings(actor: Actor, edits) -> list[str]:
    unauthorized: list[str] = []
    for edit in edits:
        if edit.op != "create":
            continue
        security = edit.security or {"classification": "internal"}
        if edit.type is None:
            raw_compartments = security.get("compartments", [])
            compartments = [str(item) for item in raw_compartments] if isinstance(raw_compartments, list) else []
            allowed = policy.can_read_marking(actor, str(security.get("classification", "internal")), compartments)
        else:
            allowed = policy.can_see_object(actor, edit.type, security)
        if not allowed:
            unauthorized.append(edit.rid or edit.type or "created object")
    return unauthorized


def _function_trace(action: ActionTypeModel) -> dict[str, str]:
    return {
        "key": str(action.definition.get("function_key", action.key)),
        "version": str(action.definition.get("function_version", "v1")),
    }


def _attach_audit_to_outbox(
    db: Session,
    *,
    idempotency_key: str,
    audit: AuditLogModel,
    approval_id: int | None,
) -> None:
    event = (
        db.execute(
            select(OutboxModel)
            .where(OutboxModel.topic == "ontology.edits.applied")
            .order_by(OutboxModel.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if event is None or event.payload.get("idempotency_key") != idempotency_key:
        return
    payload = {
        **event.payload,
        "audit_id": audit.id,
    }
    if approval_id is not None:
        payload["approval_id"] = approval_id
    event.payload = payload


def invoke(
    db: Session,
    action: ActionTypeModel,
    actor: Actor,
    req: ActionInvoke,
    *,
    approved_by_approval_id: int | None = None,
    is_agent: bool = False,
) -> ActionResult:
    with tracer.start_as_current_span("action.invoke") as span:
        action_key = action.key
        span.set_attribute("action.key", action_key)
        span.set_attribute("actor.id", actor.id)

        # 1. permission
        if not policy.can_perform_action(actor, action_key):
            audit = write_audit(
                db,
                actor=actor.id,
                action_key=action_key,
                purpose=req.purpose,
                decision={"allowed": False, "reason": "no action grant"},
                edits=[],
                simulation={},
                status="denied",
                is_agent=is_agent,
            )
            db.commit()
            return ActionResult(status="denied", reason="actor lacks permission for this action", audit_id=audit.id)

        # 2. function -> edits
        fn = ACTION_FUNCTIONS.get(action_key)
        if fn is None:
            return ActionResult(status="denied", reason=f"no function bound to {action_key}")
        function_trace = _function_trace(action)
        input_unauthorized = _unauthorized_rids(db, actor, _rids_in_value(req.input))
        if input_unauthorized:
            audit = write_audit(
                db,
                actor=actor.id,
                action_key=action_key,
                purpose=req.purpose,
                decision={
                    "allowed": False,
                    "reason": "actor is not authorized for action target",
                    "function": function_trace,
                    "target_rids": input_unauthorized,
                },
                edits=[],
                simulation={},
                status="denied",
                is_agent=is_agent,
            )
            db.commit()
            return ActionResult(
                status="denied",
                reason="actor is not authorized for action target",
                audit_id=audit.id,
            )
        try:
            proposed = fn(db, actor, req.input)
        except ValueError as exc:
            audit = write_audit(
                db,
                actor=actor.id,
                action_key=action_key,
                purpose=req.purpose,
                decision={"allowed": False, "reason": str(exc), "function": function_trace},
                edits=[],
                simulation={},
                status="denied",
                is_agent=is_agent,
            )
            db.commit()
            return ActionResult(status="denied", reason=str(exc), audit_id=audit.id)

        referenced_rids = _referenced_rids(req.input, proposed)
        unauthorized = _unauthorized_rids(db, actor, referenced_rids)
        unauthorized.extend(_unauthorized_edit_markings(actor, proposed))
        if unauthorized:
            audit = write_audit(
                db,
                actor=actor.id,
                action_key=action_key,
                purpose=req.purpose,
                decision={
                    "allowed": False,
                    "reason": "actor is not authorized for action target",
                    "function": function_trace,
                    "target_rids": unauthorized,
                },
                edits=[],
                simulation={},
                status="denied",
                is_agent=is_agent,
            )
            db.commit()
            return ActionResult(
                status="denied",
                reason="actor is not authorized for action target",
                audit_id=audit.id,
            )

        # 3. simulate (no side effects)
        sim = edit_engine.simulate(db, proposed)

        # 4. approval gate (mandatory-marking driven)
        gate_levels = action.definition.get("approval_when_classification_in", [])
        target_levels = _rid_classifications(db, referenced_rids)
        needs_approval = any(lv in gate_levels for lv in target_levels)

        proposed_payloads = [edit_engine.audit_payload(e) for e in proposed]
        compensation = edit_engine.compensation_plan(db, proposed)

        if req.dry_run:
            audit = write_audit(
                db,
                actor=actor.id,
                action_key=action_key,
                purpose=req.purpose,
                decision={"allowed": True, "needs_approval": needs_approval, "function": function_trace},
                edits=proposed_payloads,
                simulation=sim,
                status="simulated",
                is_agent=is_agent,
            )
            db.commit()
            return ActionResult(
                status="simulated",
                edits=proposed_payloads,
                simulation=sim,
                audit_id=audit.id,
                reason="dry_run" + (" (approval would be required)" if needs_approval else ""),
                needs_approval=needs_approval,
            )

        if needs_approval and not req.approve:
            approval = ApprovalRequestModel(
                action_key=action_key,
                requested_by=actor.id,
                request_input=req.input,
                purpose=req.purpose,
                simulation=sim,
                status="pending",
            )
            db.add(approval)
            db.flush()
            audit = write_audit(
                db,
                actor=actor.id,
                action_key=action_key,
                purpose=req.purpose,
                decision={
                    "allowed": True,
                    "needs_approval": True,
                    "function": function_trace,
                    "approval_id": approval.id,
                },
                edits=[],
                simulation=sim,
                status="pending_approval",
                is_agent=is_agent,
            )
            approval.audit_id = audit.id
            db.commit()
            return ActionResult(
                status="pending_approval",
                simulation=sim,
                audit_id=audit.id,
                approval_id=approval.id,
                reason="target classification requires approval; re-invoke with approve=true",
                needs_approval=True,
            )

        approval_request: ApprovalRequestModel | None = None
        if needs_approval and req.approve:
            approval_request = (
                db.get(ApprovalRequestModel, approved_by_approval_id) if approved_by_approval_id else None
            )
            if approval_request is None:
                audit = write_audit(
                    db,
                    actor=actor.id,
                    action_key=action_key,
                    purpose=req.purpose,
                    decision={
                        "allowed": False,
                        "reason": "approval_id is required for approval-gated actions",
                        "function": function_trace,
                    },
                    edits=[],
                    simulation=sim,
                    status="denied",
                    is_agent=is_agent,
                )
                db.commit()
                return ActionResult(
                    status="denied",
                    reason="approval_id is required for approval-gated actions",
                    audit_id=audit.id,
                    needs_approval=True,
                )
            if (
                approval_request.status != "pending"
                or approval_request.action_key != action_key
                or approval_request.request_input != req.input
            ):
                audit = write_audit(
                    db,
                    actor=actor.id,
                    action_key=action_key,
                    purpose=req.purpose,
                    decision={
                        "allowed": False,
                        "reason": "approval request does not match this action invocation",
                        "function": function_trace,
                        "approval_id": approval_request.id,
                    },
                    edits=[],
                    simulation=sim,
                    status="denied",
                    is_agent=is_agent,
                )
                db.commit()
                return ActionResult(
                    status="denied",
                    reason="approval request does not match this action invocation",
                    audit_id=audit.id,
                    approval_id=approval_request.id,
                    needs_approval=True,
                )

        # 5. apply (idempotent) + audit
        idempotency_key = _idempotency_key(action_key, req.input)
        try:
            applied = edit_engine.apply(
                db,
                proposed,
                actor=actor.id,
                tenant_key=actor.tenant_id,
                action_key=action_key,
                idempotency_key=idempotency_key,
            )
        except ValueError as exc:
            db.rollback()
            audit = write_audit(
                db,
                actor=actor.id,
                action_key=action_key,
                purpose=req.purpose,
                decision={"allowed": False, "reason": str(exc), "function": function_trace},
                edits=[],
                simulation=sim,
                status="denied",
                is_agent=is_agent,
            )
            db.commit()
            return ActionResult(status="denied", reason=str(exc), audit_id=audit.id)
        audit = write_audit(
            db,
            actor=actor.id,
            action_key=action_key,
            purpose=req.purpose,
            decision={
                "allowed": True,
                "needs_approval": needs_approval,
                "approved": req.approve,
                "function": function_trace,
                "compensation": compensation,
                **({"approval_id": approved_by_approval_id} if approved_by_approval_id is not None else {}),
            },
            edits=applied,
            simulation=sim,
            status="applied",
            is_agent=is_agent,
        )
        if applied:
            _attach_audit_to_outbox(
                db,
                idempotency_key=idempotency_key,
                audit=audit,
                approval_id=approval_request.id if approval_request is not None else None,
            )
        if approval_request is not None:
            approval_request.status = "approved"
            approval_request.decided_by = actor.id
            approval_request.decided_at = dt.datetime.now(dt.UTC)
        db.commit()
        return ActionResult(
            status="applied",
            edits=applied,
            simulation=sim,
            audit_id=audit.id,
            approval_id=approval_request.id if approval_request is not None else None,
            needs_approval=needs_approval,
        )
