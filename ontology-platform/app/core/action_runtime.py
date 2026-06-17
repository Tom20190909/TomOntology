"""Action runtime (V3 ch.3.3) — the standard chain:

invoke -> permission -> Function -> Edits -> validate -> simulate
       -> approval gate -> apply -> audit
"""

from __future__ import annotations

import hashlib
import json

from sqlalchemy.orm import Session

from app.core import edit_engine, policy
from app.core.audit import write_audit
from app.core.tracing import tracer
from app.models import ActionTypeModel, ApprovalRequestModel, ObjectModel
from app.ontology.functions import ACTION_FUNCTIONS
from app.schemas import ActionInvoke, ActionResult, Actor


def _idempotency_key(action_key: str, inp: dict) -> str:
    raw = action_key + json.dumps(inp, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _input_rid_classifications(db: Session, inp: dict) -> list[str]:
    levels = []
    for v in inp.values():
        if isinstance(v, str) and v.startswith("ri."):
            obj = db.get(ObjectModel, v)
            if obj:
                levels.append((obj.security or {}).get("classification", "internal"))
    return levels


def _function_trace(action: ActionTypeModel) -> dict[str, str]:
    return {
        "key": str(action.definition.get("function_key", action.key)),
        "version": str(action.definition.get("function_version", "v1")),
    }


def invoke(
    db: Session,
    action: ActionTypeModel,
    actor: Actor,
    req: ActionInvoke,
    *,
    approved_by_approval_id: int | None = None,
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
            )
            db.commit()
            return ActionResult(status="denied", reason="actor lacks permission for this action", audit_id=audit.id)

        # 2. function -> edits
        fn = ACTION_FUNCTIONS.get(action_key)
        if fn is None:
            return ActionResult(status="denied", reason=f"no function bound to {action_key}")
        function_trace = _function_trace(action)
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
            )
            db.commit()
            return ActionResult(status="denied", reason=str(exc), audit_id=audit.id)

        # 3. simulate (no side effects)
        sim = edit_engine.simulate(db, proposed)

        # 4. approval gate (mandatory-marking driven)
        gate_levels = action.definition.get("approval_when_classification_in", [])
        target_levels = _input_rid_classifications(db, req.input)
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
            )
            db.commit()
            return ActionResult(
                status="simulated",
                edits=proposed_payloads,
                simulation=sim,
                audit_id=audit.id,
                reason="dry_run" + (" (approval would be required)" if needs_approval else ""),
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
            )
            approval.audit_id = audit.id
            db.commit()
            return ActionResult(
                status="pending_approval",
                simulation=sim,
                audit_id=audit.id,
                approval_id=approval.id,
                reason="target classification requires approval; re-invoke with approve=true",
            )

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
                )
                db.commit()
                return ActionResult(
                    status="denied",
                    reason="approval_id is required for approval-gated actions",
                    audit_id=audit.id,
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
                )
                db.commit()
                return ActionResult(
                    status="denied",
                    reason="approval request does not match this action invocation",
                    audit_id=audit.id,
                    approval_id=approval_request.id,
                )

        # 5. apply (idempotent) + audit
        try:
            applied = edit_engine.apply(
                db,
                proposed,
                actor=actor.id,
                action_key=action_key,
                idempotency_key=_idempotency_key(action_key, req.input),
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
        )
        db.commit()
        return ActionResult(status="applied", edits=applied, simulation=sim, audit_id=audit.id)
