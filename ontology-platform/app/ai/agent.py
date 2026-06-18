from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Literal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.rag import search_contexts
from app.core import action_runtime, policy
from app.core.audit import write_audit
from app.models import ActionTypeModel, AgentAutonomyEvalGateModel, AgentToolBindingModel, ApprovalRequestModel
from app.schemas import ActionInvoke, Actor, AgentInvokeOut, AgentInvokeRequest, OntologyRagContextOut

AGENT_ACTION_KEY = "ai.agent.invoke"
AGENT_ACTOR_PREFIX = "agent:"
AutonomyTier = Literal["T0", "T1", "T2", "T3"]
TIER_RANK = {"T0": 0, "T1": 1, "T2": 2, "T3": 3}
BOUNDED_T2_RISK_TIERS = {"low", "medium"}


def _agent_actor_id(actor: Actor) -> str:
    return f"{AGENT_ACTOR_PREFIX}{actor.id}"


def _draft_idempotency_key(actor: Actor, req: AgentInvokeRequest) -> str:
    raw = {
        "actor": _agent_actor_id(actor),
        "action_key": req.action_key,
        "action_input": req.action_input,
        "purpose": req.purpose,
    }
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    return f"agent-draft:{digest[:32]}"


def _autonomy_gate_scope(req: AgentInvokeRequest) -> str:
    if req.action_key is not None:
        return f"action:{req.action_key}"
    base_type = req.base_type or "*"
    return f"read:{base_type}"


def _latest_autonomy_eval_gate(
    db: Session,
    *,
    actor: Actor,
    autonomy_tier: AutonomyTier,
    scope: str,
) -> AgentAutonomyEvalGateModel | None:
    policy.install_database_policy_context(db, actor)
    return (
        db.execute(
            select(AgentAutonomyEvalGateModel)
            .where(
                AgentAutonomyEvalGateModel.tenant_key == actor.tenant_id,
                AgentAutonomyEvalGateModel.autonomy_tier == autonomy_tier,
                AgentAutonomyEvalGateModel.scope == scope,
                AgentAutonomyEvalGateModel.expires_at > dt.datetime.now(dt.UTC),
            )
            .order_by(AgentAutonomyEvalGateModel.created_at.desc(), AgentAutonomyEvalGateModel.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )


def _eval_gate_denial_extra(gate: AgentAutonomyEvalGateModel | None, scope: str) -> dict:
    extra = {
        "eval_gate_required": True,
        "eval_gate_passed": False,
        "eval_gate_scope": scope,
    }
    if gate is not None:
        extra.update(
            {
                "latest_eval_gate_id": gate.id,
                "latest_eval_gate_status": gate.status,
                "latest_eval_gate_evidence_hash": gate.evidence_hash,
            }
        )
    return extra


def _binding_for_action(db: Session, action_key: str) -> AgentToolBindingModel | None:
    return db.execute(
        select(AgentToolBindingModel).where(
            AgentToolBindingModel.binding_type == "action",
            AgentToolBindingModel.bound_to == action_key,
            AgentToolBindingModel.enabled.is_(True),
        )
    ).scalar_one_or_none()


def _existing_pending_agent_approval(
    db: Session,
    *,
    actor: Actor,
    action_key: str,
    action_input: dict,
    purpose: str | None,
    idempotency_key: str | None = None,
) -> ApprovalRequestModel | None:
    if idempotency_key is not None:
        existing = (
            db.execute(
                select(ApprovalRequestModel).where(
                    ApprovalRequestModel.idempotency_key == idempotency_key,
                    ApprovalRequestModel.status == "pending",
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            return existing
    rows = (
        db.execute(
            select(ApprovalRequestModel)
            .where(
                ApprovalRequestModel.requested_by == _agent_actor_id(actor),
                ApprovalRequestModel.action_key == action_key,
                ApprovalRequestModel.status == "pending",
            )
            .order_by(ApprovalRequestModel.id)
        )
        .scalars()
        .all()
    )
    for row in rows:
        if row.request_input == action_input and row.purpose == purpose:
            return row
    return None


def _context_outputs(contexts: list[dict]) -> list[OntologyRagContextOut]:
    return [OntologyRagContextOut(**context) for context in contexts]


def _audit_agent_step(
    db: Session,
    actor: Actor,
    req: AgentInvokeRequest,
    *,
    decision: dict,
    simulation: dict,
    status: str,
) -> int:
    audit = write_audit(
        db,
        actor=_agent_actor_id(actor),
        action_key=AGENT_ACTION_KEY,
        purpose=req.purpose,
        decision=decision,
        edits=[],
        simulation=simulation,
        status=status,
        is_agent=True,
    )
    return audit.id


def _deny(
    db: Session,
    actor: Actor,
    req: AgentInvokeRequest,
    reason: str,
    *,
    decision_extra: dict | None = None,
) -> AgentInvokeOut:
    decision = {
        "allowed": False,
        "reason": reason,
        "autonomy_tier": req.autonomy_tier,
        **({"action_key": req.action_key} if req.action_key else {}),
    }
    if decision_extra:
        decision.update(decision_extra)
    audit_id = _audit_agent_step(
        db,
        actor,
        req,
        decision=decision,
        simulation={},
        status="denied",
    )
    db.commit()
    return AgentInvokeOut(
        status="denied",
        autonomy_tier=req.autonomy_tier,
        message=reason,
        audit_id=audit_id,
    )


def invoke_agent(db: Session, actor: Actor, req: AgentInvokeRequest) -> AgentInvokeOut:
    if req.autonomy_tier == "T0" and req.action_key is not None:
        return _deny(db, actor, req, "T0 agents cannot draft or invoke actions")
    if req.autonomy_tier == "T3":
        gate_scope = _autonomy_gate_scope(req)
        gate = _latest_autonomy_eval_gate(db, actor=actor, autonomy_tier=req.autonomy_tier, scope=gate_scope)
        decision_extra = {
            "eval_gate_required": True,
            "eval_gate_passed": gate is not None and gate.status == "passed",
            "eval_gate_scope": gate_scope,
            "t3_enabled": False,
        }
        if gate is not None and gate.status == "passed":
            decision_extra["eval_gate_id"] = gate.id
            decision_extra["eval_gate_evidence_hash"] = gate.evidence_hash
        elif gate is not None:
            decision_extra["latest_eval_gate_id"] = gate.id
            decision_extra["latest_eval_gate_status"] = gate.status
            decision_extra["latest_eval_gate_evidence_hash"] = gate.evidence_hash
        return _deny(
            db,
            actor,
            req,
            "T3 autonomy is not enabled until stronger eval evidence exists",
            decision_extra=decision_extra,
        )

    binding: AgentToolBindingModel | None = None
    action: ActionTypeModel | None = None
    autonomy_gate: AgentAutonomyEvalGateModel | None = None
    if req.action_key is not None:
        binding = _binding_for_action(db, req.action_key)
        action = db.get(ActionTypeModel, req.action_key)
        if binding is None or action is None or not policy.tenant_can_use_action_type(db, actor, action):
            return _deny(db, actor, req, "agent tool is not bound or installed")
        if not policy.can_perform_action(actor, req.action_key):
            return _deny(db, actor, req, "actor lacks permission for this agent tool")
        if TIER_RANK[req.autonomy_tier] < TIER_RANK[str(binding.autonomy_tier)]:
            return _deny(db, actor, req, "requested autonomy tier is below the tool requirement")
        if req.autonomy_tier == "T2":
            gate_scope = _autonomy_gate_scope(req)
            gate = _latest_autonomy_eval_gate(db, actor=actor, autonomy_tier=req.autonomy_tier, scope=gate_scope)
            if gate is None or gate.status != "passed":
                return _deny(
                    db,
                    actor,
                    req,
                    "T2 action autonomy requires a passing autonomy eval gate",
                    decision_extra=_eval_gate_denial_extra(gate, gate_scope),
                )
            autonomy_gate = gate
            if str(binding.risk_tier) not in BOUNDED_T2_RISK_TIERS:
                return _deny(
                    db,
                    actor,
                    req,
                    "T2 action autonomy is outside the bounded autonomy domain",
                    decision_extra={
                        "eval_gate_required": True,
                        "eval_gate_passed": True,
                        "eval_gate_id": gate.id,
                        "eval_gate_scope": gate_scope,
                        "risk_tier": binding.risk_tier,
                        "bounded_risk_tiers": sorted(BOUNDED_T2_RISK_TIERS),
                    },
                )

    contexts = search_contexts(db, actor, req.task, req.base_type, req.pipeline, req.limit)
    context_rids = [str(context["rid"]) for context in contexts]
    context_outputs = _context_outputs(contexts)

    if req.action_key is None:
        audit_id = _audit_agent_step(
            db,
            actor,
            req,
            decision={
                "allowed": True,
                "autonomy_tier": req.autonomy_tier,
                "mode": "read_only",
                "context_rids": context_rids,
            },
            simulation={},
            status="simulated",
        )
        db.commit()
        return AgentInvokeOut(
            status="completed",
            autonomy_tier=req.autonomy_tier,
            message=f"Retrieved {len(context_outputs)} ontology context object(s).",
            contexts=context_outputs,
            audit_id=audit_id,
        )

    if binding is None or action is None:
        return _deny(db, actor, req, "agent tool is not bound or installed")

    preview = action_runtime.invoke(
        db,
        action,
        actor,
        ActionInvoke(input=req.action_input, purpose=req.purpose, dry_run=True, approve=False),
        is_agent=True,
    )
    if preview.status == "denied":
        audit_id = _audit_agent_step(
            db,
            actor,
            req,
            decision={
                "allowed": False,
                "autonomy_tier": req.autonomy_tier,
                "action_key": req.action_key,
                "preview_audit_id": preview.audit_id,
                "reason": preview.reason,
            },
            simulation=preview.simulation,
            status="denied",
        )
        db.commit()
        return AgentInvokeOut(
            status="denied",
            autonomy_tier=req.autonomy_tier,
            message=preview.reason or "action preview denied",
            contexts=context_outputs,
            action=preview.model_dump(),
            audit_id=audit_id,
        )

    if req.autonomy_tier == "T2":
        if autonomy_gate is None:
            return _deny(
                db,
                actor,
                req,
                "T2 action autonomy requires a passing autonomy eval gate",
                decision_extra=_eval_gate_denial_extra(None, _autonomy_gate_scope(req)),
            )
        if preview.needs_approval:
            audit_id = _audit_agent_step(
                db,
                actor,
                req,
                decision={
                    "allowed": False,
                    "autonomy_tier": req.autonomy_tier,
                    "mode": "auto_execute_action",
                    "action_key": req.action_key,
                    "tool_binding": binding.key,
                    "risk_tier": binding.risk_tier,
                    "preview_audit_id": preview.audit_id,
                    "eval_gate_id": autonomy_gate.id,
                    "eval_gate_scope": _autonomy_gate_scope(req),
                    "reason": "approval-gated action is outside the bounded autonomy domain",
                    "context_rids": context_rids,
                },
                simulation=preview.simulation,
                status="denied",
            )
            db.commit()
            return AgentInvokeOut(
                status="denied",
                autonomy_tier=req.autonomy_tier,
                message="T2 action autonomy cannot auto-apply approval-gated actions",
                contexts=context_outputs,
                action=preview.model_dump(),
                audit_id=audit_id,
            )

        applied = action_runtime.invoke(
            db,
            action,
            actor,
            ActionInvoke(input=req.action_input, purpose=req.purpose, dry_run=False, approve=False),
            is_agent=True,
        )
        if applied.status != "applied":
            audit_id = _audit_agent_step(
                db,
                actor,
                req,
                decision={
                    "allowed": False,
                    "autonomy_tier": req.autonomy_tier,
                    "mode": "auto_execute_action",
                    "action_key": req.action_key,
                    "tool_binding": binding.key,
                    "risk_tier": binding.risk_tier,
                    "preview_audit_id": preview.audit_id,
                    "action_audit_id": applied.audit_id,
                    "eval_gate_id": autonomy_gate.id,
                    "eval_gate_scope": _autonomy_gate_scope(req),
                    "reason": applied.reason,
                    "context_rids": context_rids,
                },
                simulation=applied.simulation,
                status="denied",
            )
            db.commit()
            return AgentInvokeOut(
                status="denied",
                autonomy_tier=req.autonomy_tier,
                message=applied.reason or "T2 automatic action was not applied",
                contexts=context_outputs,
                action=applied.model_dump(),
                audit_id=audit_id,
                approval_id=applied.approval_id,
            )

        audit_id = _audit_agent_step(
            db,
            actor,
            req,
            decision={
                "allowed": True,
                "autonomy_tier": req.autonomy_tier,
                "mode": "auto_execute_action",
                "action_key": req.action_key,
                "tool_binding": binding.key,
                "risk_tier": binding.risk_tier,
                "preview_audit_id": preview.audit_id,
                "action_audit_id": applied.audit_id,
                "eval_gate_id": autonomy_gate.id,
                "eval_gate_scope": _autonomy_gate_scope(req),
                "eval_gate_evidence_hash": autonomy_gate.evidence_hash,
                "context_rids": context_rids,
            },
            simulation=applied.simulation,
            status="applied",
        )
        db.commit()
        return AgentInvokeOut(
            status="applied",
            autonomy_tier=req.autonomy_tier,
            message="Action automatically applied under T2 autonomy gate.",
            contexts=context_outputs,
            action=applied.model_dump(),
            audit_id=audit_id,
            approval_id=applied.approval_id,
        )

    draft_idempotency_key = _draft_idempotency_key(actor, req)
    existing_approval = _existing_pending_agent_approval(
        db,
        actor=actor,
        action_key=req.action_key,
        action_input=req.action_input,
        purpose=req.purpose,
        idempotency_key=draft_idempotency_key,
    )
    if existing_approval is not None:
        audit_id = _audit_agent_step(
            db,
            actor,
            req,
            decision={
                "allowed": True,
                "autonomy_tier": req.autonomy_tier,
                "mode": "draft_action",
                "action_key": req.action_key,
                "tool_binding": binding.key,
                "risk_tier": binding.risk_tier,
                "preview_audit_id": preview.audit_id,
                "approval_id": existing_approval.id,
                "reused_approval": True,
                "context_rids": context_rids,
            },
            simulation=preview.simulation,
            status="pending_approval",
        )
        db.commit()
        return AgentInvokeOut(
            status="drafted",
            autonomy_tier=req.autonomy_tier,
            message="Existing action draft is already in the approval queue.",
            contexts=context_outputs,
            action=preview.model_dump(),
            audit_id=audit_id,
            approval_id=existing_approval.id,
        )

    approval = ApprovalRequestModel(
        action_key=req.action_key,
        requested_by=_agent_actor_id(actor),
        request_input=req.action_input,
        purpose=req.purpose,
        simulation=preview.simulation,
        status="pending",
        idempotency_key=draft_idempotency_key,
    )
    db.add(approval)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing_approval = _existing_pending_agent_approval(
            db,
            actor=actor,
            action_key=req.action_key,
            action_input=req.action_input,
            purpose=req.purpose,
            idempotency_key=draft_idempotency_key,
        )
        if existing_approval is None:
            raise
        audit_id = _audit_agent_step(
            db,
            actor,
            req,
            decision={
                "allowed": True,
                "autonomy_tier": req.autonomy_tier,
                "mode": "draft_action",
                "action_key": req.action_key,
                "tool_binding": binding.key,
                "risk_tier": binding.risk_tier,
                "preview_audit_id": preview.audit_id,
                "approval_id": existing_approval.id,
                "reused_approval": True,
                "idempotency_conflict": True,
                "context_rids": context_rids,
            },
            simulation=preview.simulation,
            status="pending_approval",
        )
        db.commit()
        return AgentInvokeOut(
            status="drafted",
            autonomy_tier=req.autonomy_tier,
            message="Existing action draft is already in the approval queue.",
            contexts=context_outputs,
            action=preview.model_dump(),
            audit_id=audit_id,
            approval_id=existing_approval.id,
        )
    audit_id = _audit_agent_step(
        db,
        actor,
        req,
        decision={
            "allowed": True,
            "autonomy_tier": req.autonomy_tier,
            "mode": "draft_action",
            "action_key": req.action_key,
            "tool_binding": binding.key,
            "risk_tier": binding.risk_tier,
            "preview_audit_id": preview.audit_id,
            "approval_id": approval.id,
            "context_rids": context_rids,
        },
        simulation=preview.simulation,
        status="pending_approval",
    )
    approval.audit_id = audit_id
    db.commit()
    return AgentInvokeOut(
        status="drafted",
        autonomy_tier=req.autonomy_tier,
        message="Action draft was placed into the approval queue.",
        contexts=context_outputs,
        action=preview.model_dump(),
        audit_id=audit_id,
        approval_id=approval.id,
    )
