from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core import edit_engine
from app.core import edits as E
from app.db import SessionLocal
from app.models import ApprovalRequestModel, AuditLogModel, EditLogModel
from app.projections.worker import run_projection_once
from tests.test_smoke import ALICE, BOB, client


def _project_asset_context() -> None:
    with SessionLocal() as db:
        assert edit_engine.apply(
            db,
            [
                E.modify("ri.asset.crm", "owner", "sales"),
                E.modify("ri.asset.wiki", "owner", "it"),
            ],
            actor="bob",
            action_key="test.agent_context_projection",
            idempotency_key=None,
        )
        run_projection_once(db)
        db.commit()


def test_t0_agent_reads_through_policy_gated_rag_and_audits_step() -> None:
    _project_asset_context()

    alice = client.post(
        "/ai/agent/invoke",
        json={"task": "CRM Prod", "autonomy_tier": "T0", "base_type": "Asset"},
        headers=ALICE,
    )
    bob = client.post(
        "/ai/agent/invoke",
        json={"task": "CRM Prod", "autonomy_tier": "T0", "base_type": "Asset"},
        headers=BOB,
    )

    assert alice.status_code == 200
    assert bob.status_code == 200
    assert alice.json()["status"] == "completed"
    assert alice.json()["contexts"] == []
    assert [context["rid"] for context in bob.json()["contexts"]] == ["ri.asset.crm"]

    with SessionLocal() as db:
        audit = db.execute(
            select(AuditLogModel)
            .where(AuditLogModel.action_key == "ai.agent.invoke")
            .order_by(AuditLogModel.id.desc())
            .limit(1)
        ).scalar_one()

    assert audit.is_agent is True
    assert audit.status == "simulated"
    assert audit.edits == []
    assert audit.decision["autonomy_tier"] == "T0"
    assert audit.decision["context_rids"] == ["ri.asset.crm"]


def test_t0_agent_cannot_draft_actions() -> None:
    response = client.post(
        "/ai/agent/invoke",
        json={
            "task": "revoke access",
            "autonomy_tier": "T0",
            "action_key": "asset.revoke_access",
            "action_input": {
                "person_rid": "ri.person.zhangwei",
                "asset_rid": "ri.asset.crm",
                "reason": "T0 must not draft actions",
            },
        },
        headers=BOB,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "denied"
    assert response.json()["approval_id"] is None


def test_denied_agent_action_does_not_prefetch_rag_context(monkeypatch) -> None:
    def fail_if_rag_is_called(*_args, **_kwargs):
        raise AssertionError("denied action requests must be rejected before RAG retrieval")

    monkeypatch.setattr("app.ai.agent.search_contexts", fail_if_rag_is_called)

    response = client.post(
        "/ai/agent/invoke",
        json={
            "task": "Internal Wiki",
            "autonomy_tier": "T1",
            "action_key": "asset.revoke_access",
            "action_input": {
                "person_rid": "ri.person.lina",
                "asset_rid": "ri.asset.wiki",
                "reason": "alice lacks revoke permission",
            },
        },
        headers=ALICE,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "denied"


def test_t1_agent_drafts_action_into_approval_queue_without_applying_edits() -> None:
    action_input = {
        "person_rid": "ri.person.zhangwei",
        "asset_rid": "ri.asset.crm",
        "reason": "agent drafted revocation",
    }
    with SessionLocal() as db:
        before_unlinks = db.execute(
            select(EditLogModel).where(
                EditLogModel.action_key == "asset.revoke_access",
                EditLogModel.op == "unlink",
            )
        ).all()

    response = client.post(
        "/ai/agent/invoke",
        json={
            "task": "draft revocation for CRM access",
            "autonomy_tier": "T1",
            "action_key": "asset.revoke_access",
            "action_input": action_input,
            "purpose": "security_investigation",
        },
        headers=BOB,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "drafted"
    assert body["approval_id"] is not None
    assert body["action"]["status"] == "simulated"
    assert any(edit["op"] == "unlink" for edit in body["action"]["edits"])
    assert any(edit["op"] == "unlink" for edit in body["action"]["simulation"]["changes"])

    with SessionLocal() as db:
        approval = db.get(ApprovalRequestModel, body["approval_id"])
        after_unlinks = db.execute(
            select(EditLogModel).where(
                EditLogModel.action_key == "asset.revoke_access",
                EditLogModel.op == "unlink",
            )
        ).all()
        agent_audit = db.get(AuditLogModel, body["audit_id"])
        preview_audit = db.get(AuditLogModel, body["action"]["audit_id"])

    assert approval is not None
    assert approval.status == "pending"
    assert approval.requested_by == "agent:bob"
    assert approval.request_input == action_input
    assert after_unlinks == before_unlinks
    assert agent_audit is not None
    assert agent_audit.is_agent is True
    assert agent_audit.status == "pending_approval"
    assert agent_audit.decision["approval_id"] == approval.id
    assert preview_audit is not None
    assert preview_audit.is_agent is True
    assert preview_audit.status == "simulated"


def test_t1_agent_reuses_existing_pending_approval_for_same_draft() -> None:
    action_input = {
        "person_rid": "ri.person.zhangwei",
        "asset_rid": "ri.asset.crm",
        "reason": "agent duplicate draft guard",
    }
    payload = {
        "task": "draft duplicate-safe revocation",
        "autonomy_tier": "T1",
        "action_key": "asset.revoke_access",
        "action_input": action_input,
        "purpose": "security_investigation",
    }

    first = client.post("/ai/agent/invoke", json=payload, headers=BOB).json()
    second = client.post("/ai/agent/invoke", json=payload, headers=BOB).json()

    assert first["status"] == "drafted"
    assert second["status"] == "drafted"
    assert second["approval_id"] == first["approval_id"]
    with SessionLocal() as db:
        pending = (
            db.execute(
                select(ApprovalRequestModel).where(
                    ApprovalRequestModel.requested_by == "agent:bob",
                    ApprovalRequestModel.action_key == "asset.revoke_access",
                    ApprovalRequestModel.status == "pending",
                )
            )
            .scalars()
            .all()
        )
    matching = [row for row in pending if row.request_input == action_input and row.purpose == "security_investigation"]
    assert len(matching) == 1


def test_pending_agent_approval_idempotency_is_database_enforced() -> None:
    idempotency_key = f"test-agent-approval-{uuid.uuid4().hex}"
    with SessionLocal() as db:
        db.add(
            ApprovalRequestModel(
                action_key="asset.revoke_access",
                requested_by="agent:bob",
                request_input={"asset_rid": "ri.asset.crm"},
                purpose="security_investigation",
                simulation={},
                status="pending",
                idempotency_key=idempotency_key,
            )
        )
        db.commit()

        db.add(
            ApprovalRequestModel(
                action_key="asset.revoke_access",
                requested_by="agent:bob",
                request_input={"asset_rid": "ri.asset.crm"},
                purpose="security_investigation",
                simulation={},
                status="pending",
                idempotency_key=idempotency_key,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
