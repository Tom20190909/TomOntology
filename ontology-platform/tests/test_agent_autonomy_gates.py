from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import AgentAutonomyEvalGateModel, ApprovalRequestModel, AuditLogModel, EditLogModel
from tests.test_smoke import ALICE, BOB, client

CAROL = {"X-Actor-Id": "carol"}


def _count_agent_drafts(action_key: str) -> int:
    with SessionLocal() as db:
        return int(
            db.execute(
                select(func.count())
                .select_from(ApprovalRequestModel)
                .where(
                    ApprovalRequestModel.requested_by == "agent:bob",
                    ApprovalRequestModel.action_key == action_key,
                )
            ).scalar_one()
        )


def _count_action_audits(action_key: str) -> int:
    with SessionLocal() as db:
        return int(
            db.execute(
                select(func.count()).select_from(AuditLogModel).where(AuditLogModel.action_key == action_key)
            ).scalar_one()
        )


def _count_false_positive_edits() -> int:
    with SessionLocal() as db:
        return int(
            db.execute(
                select(func.count())
                .select_from(EditLogModel)
                .where(
                    EditLogModel.action_key == "risk.mark_false_positive",
                    EditLogModel.target_rid == "ri.riskfinding.rf1",
                    EditLogModel.op == "modify",
                )
            ).scalar_one()
        )


def _gate_payload(*, scope: str, metric: float = 1.0) -> dict:
    return {
        "autonomy_tier": "T2",
        "scope": scope,
        "thresholds": {
            "tool_permission_accuracy": 0.99,
            "unauthorized_access_block_rate": 1.0,
        },
        "metrics": {
            "tool_permission_accuracy": metric,
            "unauthorized_access_block_rate": metric,
        },
        "evidence": {"eval_report_id": uuid.uuid4().hex},
        "expires_at": (dt.datetime.now(dt.UTC) + dt.timedelta(days=1)).isoformat(),
    }


def test_t2_agent_action_requires_passing_eval_gate_before_context_or_preview(monkeypatch) -> None:
    def fail_if_rag_is_called(*_args, **_kwargs):
        raise AssertionError("T2 without a passing eval gate must be denied before RAG retrieval")

    monkeypatch.setattr("app.ai.agent.search_contexts", fail_if_rag_is_called)
    before_drafts = _count_agent_drafts("risk.mark_false_positive")
    before_action_audits = _count_action_audits("risk.mark_false_positive")
    before_edits = _count_false_positive_edits()

    response = client.post(
        "/ai/agent/invoke",
        json={
            "task": "mark visible finding false positive",
            "autonomy_tier": "T2",
            "action_key": "risk.mark_false_positive",
            "action_input": {"finding_rid": "ri.riskfinding.rf1"},
            "purpose": "security_investigation",
        },
        headers=BOB,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "denied"
    assert "passing autonomy eval gate" in body["message"]
    assert body["approval_id"] is None
    assert body["contexts"] == []
    assert _count_agent_drafts("risk.mark_false_positive") == before_drafts
    assert _count_action_audits("risk.mark_false_positive") == before_action_audits
    assert _count_false_positive_edits() == before_edits

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
    assert audit is not None
    assert audit.decision["autonomy_tier"] == "T2"
    assert audit.decision["eval_gate_required"] is True
    assert audit.decision["eval_gate_passed"] is False


def test_autonomy_eval_gate_recording_requires_admin_or_auditor() -> None:
    response = client.post(
        "/platform/tenants/default/ai/autonomy/eval-gates",
        json=_gate_payload(scope="action:access.request_review"),
        headers=ALICE,
    )

    assert response.status_code == 403


def test_autonomy_eval_gate_recording_persists_thresholds_and_audit_hash() -> None:
    response = client.post(
        "/platform/tenants/default/ai/autonomy/eval-gates",
        json=_gate_payload(scope="action:access.request_review"),
        headers=CAROL,
    )

    assert response.status_code == 201
    body = response.json()
    assert body["tenant_key"] == "default"
    assert body["autonomy_tier"] == "T2"
    assert body["scope"] == "action:access.request_review"
    assert body["status"] == "passed"
    assert len(body["evidence_hash"]) == 64
    assert body["audit_id"] is not None

    with SessionLocal() as db:
        gate = db.get(AgentAutonomyEvalGateModel, body["id"])
        audit = db.get(AuditLogModel, body["audit_id"])

    assert gate is not None
    assert gate.status == "passed"
    assert gate.evidence_hash == body["evidence_hash"]
    assert audit is not None
    assert audit.action_key == "ai.autonomy.eval_gate.record"
    assert audit.decision["thresholds_met"] is True
    assert audit.simulation["gate"]["evidence_hash"] == body["evidence_hash"]


def test_failed_autonomy_eval_gate_does_not_satisfy_t2_execution_gate(monkeypatch) -> None:
    failed_gate = client.post(
        "/platform/tenants/default/ai/autonomy/eval-gates",
        json=_gate_payload(scope="action:risk.mark_false_positive", metric=0.5),
        headers=BOB,
    )
    assert failed_gate.status_code == 201
    assert failed_gate.json()["status"] == "failed"

    def fail_if_rag_is_called(*_args, **_kwargs):
        raise AssertionError("failed eval gates must not allow RAG retrieval")

    monkeypatch.setattr("app.ai.agent.search_contexts", fail_if_rag_is_called)
    before_edits = _count_false_positive_edits()
    response = client.post(
        "/ai/agent/invoke",
        json={
            "task": "mark visible finding false positive",
            "autonomy_tier": "T2",
            "action_key": "risk.mark_false_positive",
            "action_input": {"finding_rid": "ri.riskfinding.rf1"},
            "purpose": "security_investigation",
        },
        headers=BOB,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "denied"
    assert _count_false_positive_edits() == before_edits

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
    assert audit is not None
    assert audit.decision["autonomy_tier"] == "T2"
    assert audit.decision["eval_gate_required"] is True
    assert audit.decision["eval_gate_passed"] is False


def test_t3_agent_action_fails_closed_until_stronger_eval_gate_exists(monkeypatch) -> None:
    def fail_if_rag_is_called(*_args, **_kwargs):
        raise AssertionError("T3 without a stronger eval gate must be denied before RAG retrieval")

    monkeypatch.setattr("app.ai.agent.search_contexts", fail_if_rag_is_called)
    before_drafts = _count_agent_drafts("risk.mark_false_positive")
    before_action_audits = _count_action_audits("risk.mark_false_positive")

    response = client.post(
        "/ai/agent/invoke",
        json={
            "task": "mark visible finding false positive",
            "autonomy_tier": "T3",
            "action_key": "risk.mark_false_positive",
            "action_input": {"finding_rid": "ri.riskfinding.rf1"},
            "purpose": "security_investigation",
        },
        headers=BOB,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "denied"
    assert "T3 autonomy is not enabled" in body["message"]
    assert body["approval_id"] is None
    assert _count_agent_drafts("risk.mark_false_positive") == before_drafts
    assert _count_action_audits("risk.mark_false_positive") == before_action_audits
