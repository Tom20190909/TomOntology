from __future__ import annotations

from sqlalchemy import select

from app.db import SessionLocal
from app.models import ApprovalRequestModel, AuditLogModel
from tests.test_smoke import BOB, client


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
