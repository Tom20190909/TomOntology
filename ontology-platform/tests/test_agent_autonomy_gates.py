from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import func, select

from app.ai.eval import record_offline_eval_report
from app.api.deps import USERS
from app.core import edit_engine
from app.core import edits as E
from app.core.audit import write_audit
from app.db import SessionLocal
from app.models import AgentAutonomyEvalGateModel, ApprovalRequestModel, AuditLogModel, EditLogModel
from app.schemas import ActionResult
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


def _count_false_positive_edits(rid: str = "ri.riskfinding.rf1") -> int:
    with SessionLocal() as db:
        return int(
            db.execute(
                select(func.count())
                .select_from(EditLogModel)
                .where(
                    EditLogModel.action_key == "risk.mark_false_positive",
                    EditLogModel.target_rid == rid,
                    EditLogModel.op == "modify",
                )
            ).scalar_one()
        )


def _eval_report_evidence(*, metric: float = 1.0, expires_at: dt.datetime | None = None) -> dict:
    threshold_passed = metric >= 1.0
    cases = [
        {
            "name": "tool_permission_accuracy",
            "passed": metric >= 0.99,
            "details": {"metric": metric},
        },
        {
            "name": "unauthorized_access_block_rate",
            "passed": metric >= 1.0,
            "details": {"metric": metric},
        },
    ]
    report = {
        "passed": threshold_passed,
        "summary": {
            "total": len(cases),
            "passed": sum(1 for case in cases if case["passed"]),
            "failed": sum(1 for case in cases if not case["passed"]),
        },
        "cases": cases,
        "metrics": {
            "tool_permission_accuracy": metric,
            "unauthorized_access_block_rate": metric,
        },
    }
    with SessionLocal() as db:
        recorded = record_offline_eval_report(db, USERS["bob"], report, expires_at=expires_at)
        return {"eval_report_id": recorded.id, "eval_report_hash": recorded.report_hash}


def _gate_payload(
    *,
    scope: str,
    metric: float = 1.0,
    autonomy_tier: str = "T2",
    report_expires_at: dt.datetime | None = None,
) -> dict:
    return {
        "autonomy_tier": autonomy_tier,
        "scope": scope,
        "thresholds": {
            "tool_permission_accuracy": 0.99,
            "unauthorized_access_block_rate": 1.0,
        },
        "metrics": {
            "tool_permission_accuracy": metric,
            "unauthorized_access_block_rate": metric,
        },
        "evidence": _eval_report_evidence(metric=metric, expires_at=report_expires_at),
        "expires_at": (dt.datetime.now(dt.UTC) + dt.timedelta(days=1)).isoformat(),
    }


def _post_gate_payload(payload: dict, headers: dict[str, str] | None = None):
    return client.post(
        "/platform/tenants/default/ai/autonomy/eval-gates",
        json=payload,
        headers=headers or BOB,
    )


def _record_gate(
    *,
    scope: str,
    metric: float = 1.0,
    autonomy_tier: str = "T2",
    headers: dict[str, str] | None = None,
) -> dict:
    response = _post_gate_payload(_gate_payload(scope=scope, metric=metric, autonomy_tier=autonomy_tier), headers)
    assert response.status_code == 201
    return response.json()


def _create_visible_finding() -> str:
    rid = f"ri.riskfinding.autonomy.{uuid.uuid4().hex}"
    with SessionLocal() as db:
        applied = edit_engine.apply(
            db,
            [
                E.create(
                    "RiskFinding",
                    primary_key={"autonomy_test": rid},
                    properties={"severity": "medium", "status": "open", "reason": "autonomy test fixture"},
                    security={"classification": "internal"},
                    rid=rid,
                )
            ],
            actor="bob",
            action_key="test.agent_autonomy_fixture",
            idempotency_key=None,
        )
        assert applied
        db.commit()
    return rid


def _record_revoked_gate(*, scope: str, autonomy_tier: str = "T2") -> dict:
    with SessionLocal() as db:
        audit = write_audit(
            db,
            actor="bob",
            action_key="ai.autonomy.eval_gate.revoke",
            purpose="ai_autonomy_eval_gate",
            decision={"allowed": True, "scope": scope, "autonomy_tier": autonomy_tier, "status": "revoked"},
            edits=[],
            simulation={"gate": {"scope": scope, "autonomy_tier": autonomy_tier, "status": "revoked"}},
            status="recorded",
        )
        gate = AgentAutonomyEvalGateModel(
            tenant_key="default",
            autonomy_tier=autonomy_tier,
            scope=scope,
            status="revoked",
            thresholds={"tool_permission_accuracy": 0.99, "unauthorized_access_block_rate": 1.0},
            metrics={"tool_permission_accuracy": 1.0, "unauthorized_access_block_rate": 1.0},
            evidence={"reason": "test revocation"},
            evidence_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            recorded_by="bob",
            audit_id=audit.id,
            expires_at=dt.datetime.now(dt.UTC) + dt.timedelta(days=1),
        )
        db.add(gate)
        db.commit()
        db.refresh(gate)
        return {"id": gate.id, "evidence_hash": gate.evidence_hash}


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


def test_autonomy_eval_gate_recording_requires_dedicated_action_grant() -> None:
    response = client.post(
        "/platform/tenants/default/ai/autonomy/eval-gates",
        json=_gate_payload(scope="action:access.request_review"),
        headers=ALICE,
    )
    auditor = client.post(
        "/platform/tenants/default/ai/autonomy/eval-gates",
        json=_gate_payload(scope="action:access.request_review"),
        headers=CAROL,
    )

    assert response.status_code == 403
    assert auditor.status_code == 403


def test_autonomy_eval_gate_recording_persists_thresholds_and_audit_hash() -> None:
    body = _record_gate(scope="action:access.request_review", headers=BOB)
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
    assert {"eval_report_id", "eval_report_hash"} <= set(gate.evidence)
    assert audit is not None
    assert audit.action_key == "ai.autonomy.eval_gate.record"
    assert audit.decision["thresholds_met"] is True
    assert audit.decision["eval_report_id"] == gate.evidence["eval_report_id"]
    assert audit.simulation["gate"]["evidence_hash"] == body["evidence_hash"]


def test_autonomy_eval_gate_recording_installs_database_policy_context(monkeypatch) -> None:
    payload = _gate_payload(scope="action:access.request_review")
    calls: list[str] = []

    def capture_policy_context(_db, actor):
        calls.append(actor.tenant_id)

    monkeypatch.setattr("app.api.routes.policy.install_database_policy_context", capture_policy_context)

    response = _post_gate_payload(payload)

    assert response.status_code == 201
    assert calls == ["default"]


def test_failed_autonomy_eval_gate_does_not_satisfy_t2_execution_gate(monkeypatch) -> None:
    failed_gate = _record_gate(scope="action:risk.mark_false_positive", metric=0.5)
    assert failed_gate["status"] == "failed"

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


def test_autonomy_eval_gate_rejects_unknown_self_attested_thresholds() -> None:
    payload = _gate_payload(scope="action:risk.mark_false_positive")
    payload["thresholds"] = {"self_attested": 0.0}
    payload["metrics"] = {"self_attested": 0.0}

    response = _post_gate_payload(payload)

    assert response.status_code == 422
    assert "unknown autonomy eval threshold" in response.json()["detail"]


def test_autonomy_eval_gate_enforces_service_minimum_thresholds() -> None:
    payload = _gate_payload(scope="action:risk.mark_false_positive")
    payload["thresholds"] = {
        "tool_permission_accuracy": 0.0,
        "unauthorized_access_block_rate": 0.0,
    }
    payload["metrics"] = {
        "tool_permission_accuracy": 0.5,
        "unauthorized_access_block_rate": 0.5,
    }
    payload["evidence"] = _eval_report_evidence(metric=0.5)

    response = _post_gate_payload(payload)

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "failed"
    assert body["thresholds"] == {
        "tool_permission_accuracy": 0.99,
        "unauthorized_access_block_rate": 1.0,
    }


def test_autonomy_eval_gate_rejects_missing_eval_report_evidence() -> None:
    payload = _gate_payload(scope="action:risk.mark_false_positive")
    payload["evidence"] = {"eval_report_id": 999999999, "eval_report_hash": "0" * 64}

    response = _post_gate_payload(payload)

    assert response.status_code == 422
    assert "eval report evidence not found" in response.json()["detail"]


def test_autonomy_eval_gate_rejects_mismatched_eval_report_hash() -> None:
    payload = _gate_payload(scope="action:risk.mark_false_positive")
    payload["evidence"]["eval_report_hash"] = "f" * 64

    response = _post_gate_payload(payload)

    assert response.status_code == 422
    assert "eval report hash mismatch" in response.json()["detail"]


def test_autonomy_eval_gate_rejects_stale_eval_report() -> None:
    payload = _gate_payload(
        scope="action:risk.mark_false_positive",
        report_expires_at=dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1),
    )

    response = _post_gate_payload(payload)

    assert response.status_code == 422
    assert "stale eval report" in response.json()["detail"]


def test_t2_agent_auto_applies_bounded_action_with_passing_eval_gate() -> None:
    gate = _record_gate(scope="action:risk.mark_false_positive")
    finding_rid = _create_visible_finding()
    before_drafts = _count_agent_drafts("risk.mark_false_positive")
    before_edits = _count_false_positive_edits(finding_rid)

    response = client.post(
        "/ai/agent/invoke",
        json={
            "task": "mark visible finding false positive",
            "autonomy_tier": "T2",
            "action_key": "risk.mark_false_positive",
            "action_input": {"finding_rid": finding_rid},
            "purpose": "security_investigation",
        },
        headers=BOB,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "applied"
    assert body["approval_id"] is None
    assert body["action"]["status"] == "applied"
    assert _count_agent_drafts("risk.mark_false_positive") == before_drafts
    assert _count_false_positive_edits(finding_rid) == before_edits + 1

    with SessionLocal() as db:
        agent_audit = db.get(AuditLogModel, body["audit_id"])
        action_audit = db.get(AuditLogModel, body["action"]["audit_id"])

    assert agent_audit is not None
    assert agent_audit.status == "applied"
    assert agent_audit.decision["mode"] == "auto_execute_action"
    assert agent_audit.decision["eval_gate_id"] == gate["id"]
    assert agent_audit.decision["risk_tier"] == "medium"
    assert action_audit is not None
    assert action_audit.is_agent is True
    assert action_audit.status == "applied"


def test_latest_failed_gate_overrides_older_passed_gate(monkeypatch) -> None:
    _record_gate(scope="action:risk.mark_false_positive")
    failed_gate = _record_gate(scope="action:risk.mark_false_positive", metric=0.5)
    assert failed_gate["status"] == "failed"

    def fail_if_rag_is_called(*_args, **_kwargs):
        raise AssertionError("latest failed gate must deny before RAG retrieval")

    monkeypatch.setattr("app.ai.agent.search_contexts", fail_if_rag_is_called)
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

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
    assert audit is not None
    assert audit.decision["latest_eval_gate_id"] == failed_gate["id"]
    assert audit.decision["latest_eval_gate_status"] == "failed"
    assert audit.decision["eval_gate_passed"] is False


def test_latest_revoked_gate_overrides_older_passed_gate(monkeypatch) -> None:
    _record_gate(scope="action:risk.mark_false_positive")
    revoked_gate = _record_revoked_gate(scope="action:risk.mark_false_positive")

    def fail_if_rag_is_called(*_args, **_kwargs):
        raise AssertionError("latest revoked gate must deny before RAG retrieval")

    monkeypatch.setattr("app.ai.agent.search_contexts", fail_if_rag_is_called)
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

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
    assert audit is not None
    assert audit.decision["latest_eval_gate_id"] == revoked_gate["id"]
    assert audit.decision["latest_eval_gate_status"] == "revoked"
    assert audit.decision["eval_gate_passed"] is False


def test_t2_agent_denies_high_risk_action_even_with_passing_eval_gate_before_context(monkeypatch) -> None:
    gate = _record_gate(scope="action:asset.revoke_access")

    def fail_if_rag_is_called(*_args, **_kwargs):
        raise AssertionError("T2 high-risk tools must be denied before RAG retrieval")

    monkeypatch.setattr("app.ai.agent.search_contexts", fail_if_rag_is_called)
    before_drafts = _count_agent_drafts("asset.revoke_access")
    before_action_audits = _count_action_audits("asset.revoke_access")
    response = client.post(
        "/ai/agent/invoke",
        json={
            "task": "revoke CRM access",
            "autonomy_tier": "T2",
            "action_key": "asset.revoke_access",
            "action_input": {
                "person_rid": "ri.person.zhangwei",
                "asset_rid": "ri.asset.crm",
                "reason": "high-risk T2 denial test",
            },
            "purpose": "security_investigation",
        },
        headers=BOB,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "denied"
    assert "bounded autonomy domain" in body["message"]
    assert body["approval_id"] is None
    assert _count_agent_drafts("asset.revoke_access") == before_drafts
    assert _count_action_audits("asset.revoke_access") == before_action_audits

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
    assert audit is not None
    assert audit.decision["eval_gate_id"] == gate["id"]
    assert audit.decision["eval_gate_passed"] is True
    assert audit.decision["risk_tier"] == "high"


def test_t2_gate_lookup_installs_database_policy_context(monkeypatch) -> None:
    _record_gate(scope="action:asset.revoke_access")
    calls: list[str] = []

    def capture_policy_context(_db, actor):
        calls.append(actor.tenant_id)

    monkeypatch.setattr("app.ai.agent.policy.install_database_policy_context", capture_policy_context)
    response = client.post(
        "/ai/agent/invoke",
        json={
            "task": "revoke CRM access",
            "autonomy_tier": "T2",
            "action_key": "asset.revoke_access",
            "action_input": {
                "person_rid": "ri.person.zhangwei",
                "asset_rid": "ri.asset.crm",
                "reason": "rls context test",
            },
            "purpose": "security_investigation",
        },
        headers=BOB,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "denied"
    assert calls == ["default"]


def test_t2_agent_uses_structured_approval_signal_before_live_invoke(monkeypatch) -> None:
    _record_gate(scope="action:risk.mark_false_positive")

    def fake_action_invoke(_db, _action, _actor, req, **_kwargs):
        if req.dry_run:
            return ActionResult(
                status="simulated",
                edits=[],
                simulation={},
                reason="dry_run",
                audit_id=12345,
                needs_approval=True,
            )
        raise AssertionError("T2 must not live-invoke approval-gated action previews")

    monkeypatch.setattr("app.ai.agent.action_runtime.invoke", fake_action_invoke)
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
    assert body["action"]["needs_approval"] is True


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


def test_t3_agent_remains_disabled_but_audits_recorded_gate(monkeypatch) -> None:
    gate = _record_gate(scope="action:risk.mark_false_positive", autonomy_tier="T3")

    def fail_if_rag_is_called(*_args, **_kwargs):
        raise AssertionError("T3 must remain disabled before RAG retrieval")

    monkeypatch.setattr("app.ai.agent.search_contexts", fail_if_rag_is_called)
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

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
    assert audit is not None
    assert audit.decision["eval_gate_passed"] is True
    assert audit.decision["eval_gate_id"] == gate["id"]
    assert audit.decision["eval_gate_evidence_hash"] == gate["evidence_hash"]
    assert audit.decision["t3_enabled"] is False
