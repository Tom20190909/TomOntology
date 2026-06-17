from __future__ import annotations

from sqlalchemy import select

from app.api.deps import USERS
from app.core import action_runtime
from app.core import edits as E
from app.db import SessionLocal
from app.models import ActionTypeModel, ApprovalRequestModel, AuditLogModel
from app.schemas import ActionInvoke
from tests.test_smoke import BOB, DAVE, client


def test_sensitive_action_creates_pending_approval_request() -> None:
    response = client.post(
        "/actions/asset.revoke_access/invoke",
        json={
            "input": {
                "person_rid": "ri.person.zhangwei",
                "asset_rid": "ri.asset.crm",
                "reason": "approval routing test",
            }
        },
        headers=BOB,
    )

    body = response.json()
    with SessionLocal() as db:
        approval = db.get(ApprovalRequestModel, body["approval_id"])
        audit = db.execute(select(AuditLogModel).where(AuditLogModel.id == body["audit_id"])).scalar_one()

    assert body["status"] == "pending_approval"
    assert approval is not None
    assert approval.status == "pending"
    assert approval.action_key == "asset.revoke_access"
    assert approval.requested_by == "bob"
    assert approval.request_input["asset_rid"] == "ri.asset.crm"
    assert approval.audit_id == body["audit_id"]
    assert audit.decision["approval_id"] == approval.id


def test_action_denies_actor_without_target_compartment() -> None:
    response = client.post(
        "/actions/asset.revoke_access/invoke",
        json={
            "input": {
                "person_rid": "ri.person.zhangwei",
                "asset_rid": "ri.asset.vault",
                "reason": "dave lacks project-x compartment",
            }
        },
        headers=DAVE,
    ).json()

    assert response["status"] == "denied"
    assert response["reason"] == "actor is not authorized for action target"


def test_approval_gate_uses_function_output_edit_targets(monkeypatch) -> None:
    action_key = "asset.hidden_revoke"
    with SessionLocal() as db:
        if db.get(ActionTypeModel, action_key) is None:
            db.add(
                ActionTypeModel(
                    key=action_key,
                    display_name="Hidden Revoke",
                    target_type="Asset",
                    definition={"approval_when_classification_in": ["confidential", "secret"]},
                )
            )
            db.commit()

    def hidden_revoke(_db, _actor, _input):
        return [E.unlink("ri.person.zhangwei", "accessedAsset", "ri.asset.vault")]

    monkeypatch.setitem(action_runtime.ACTION_FUNCTIONS, action_key, hidden_revoke)

    response = client.post(
        f"/actions/{action_key}/invoke",
        json={"input": {"reason": "target is derived by function"}},
        headers=BOB,
    ).json()

    assert response["status"] == "pending_approval"
    assert response["approval_id"] is not None


def test_direct_approve_without_approval_request_is_rejected() -> None:
    response = client.post(
        "/actions/asset.revoke_access/invoke",
        json={
            "input": {
                "person_rid": "ri.person.zhangwei",
                "asset_rid": "ri.asset.crm",
                "reason": "direct approve shortcut should fail",
            },
            "approve": True,
        },
        headers=BOB,
    ).json()

    assert response["status"] == "denied"
    assert response["reason"] == "approval_id is required for approval-gated actions"


def test_approval_route_applies_and_marks_approval_decision() -> None:
    pending = client.post(
        "/actions/asset.revoke_access/invoke",
        json={
            "input": {
                "person_rid": "ri.person.lina",
                "asset_rid": "ri.asset.crm",
                "reason": "approval route apply test",
            }
        },
        headers=BOB,
    ).json()

    applied = client.post(f"/approvals/{pending['approval_id']}/approve", headers=BOB).json()

    with SessionLocal() as db:
        approval = db.get(ApprovalRequestModel, pending["approval_id"])
        audit = db.execute(select(AuditLogModel).where(AuditLogModel.id == applied["audit_id"])).scalar_one()

    assert applied["status"] == "applied"
    assert approval is not None
    assert approval.status == "approved"
    assert approval.decided_by == "bob"
    assert approval.decided_at is not None
    assert audit.decision["approval_id"] == approval.id


def test_runtime_approval_apply_marks_decision_in_same_transaction() -> None:
    action_input = {
        "person_rid": "ri.person.lina",
        "asset_rid": "ri.asset.crm",
        "reason": "runtime approval atomicity test",
    }
    pending = client.post(
        "/actions/asset.revoke_access/invoke",
        json={"input": action_input},
        headers=BOB,
    ).json()

    with SessionLocal() as db:
        action = db.get(ActionTypeModel, "asset.revoke_access")
        assert action is not None

        result = action_runtime.invoke(
            db,
            action,
            USERS["bob"],
            ActionInvoke(input=action_input, approve=True),
            approved_by_approval_id=pending["approval_id"],
        )
        approval = db.get(ApprovalRequestModel, pending["approval_id"])

    assert result.status == "applied"
    assert approval is not None
    assert approval.status == "approved"
    assert approval.decided_by == "bob"
    assert approval.decided_at is not None


def test_approval_reject_route_marks_decision_without_applying_edits() -> None:
    pending = client.post(
        "/actions/asset.revoke_access/invoke",
        json={
            "input": {
                "person_rid": "ri.person.lina",
                "asset_rid": "ri.asset.crm",
                "reason": "approval reject route test",
            }
        },
        headers=BOB,
    ).json()

    rejected = client.post(f"/approvals/{pending['approval_id']}/reject", headers=BOB).json()

    with SessionLocal() as db:
        approval = db.get(ApprovalRequestModel, pending["approval_id"])
        audit = db.execute(select(AuditLogModel).where(AuditLogModel.id == rejected["audit_id"])).scalar_one()

    assert rejected["status"] == "denied"
    assert rejected["edits"] == []
    assert rejected["reason"] == "approval request rejected"
    assert approval is not None
    assert approval.status == "rejected"
    assert approval.decided_by == "bob"
    assert audit.status == "denied"
    assert audit.decision["approval_decision"] == "rejected"
    assert audit.decision["approval_id"] == approval.id
