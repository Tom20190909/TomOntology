from __future__ import annotations

from sqlalchemy import select

from app.db import SessionLocal
from app.models import ApprovalRequestModel, IamAccessGrantModel
from app.writeback.iam import run_iam_writeback_once
from tests.test_smoke import BOB, client


def test_action_preview_returns_impact_diff_without_creating_approval() -> None:
    with SessionLocal() as db:
        before_approvals = len(db.execute(select(ApprovalRequestModel)).scalars().all())

    preview = client.post(
        "/actions/asset.revoke_access/preview",
        json={
            "input": {
                "person_rid": "ri.person.zhangwei",
                "asset_rid": "ri.asset.crm",
                "reason": "preview impact test",
            }
        },
        headers=BOB,
    ).json()

    with SessionLocal() as db:
        after_approvals = len(db.execute(select(ApprovalRequestModel)).scalars().all())

    assert preview["status"] == "simulated"
    assert preview["reason"] == "dry_run (approval would be required)"
    assert preview["simulation"]["changes"] == [
        {"op": "unlink", "from": "ri.person.zhangwei", "link": "accessedAsset", "to": "ri.asset.crm"}
    ]
    assert preview["audit_id"] is not None
    assert preview["approval_id"] is None
    assert after_approvals == before_approvals


def test_action_execution_status_includes_audit_approval_and_writeback() -> None:
    with SessionLocal() as db:
        grant = db.get(IamAccessGrantModel, ("ri.person.lina", "ri.asset.vault"))
        if grant is None:
            db.add(IamAccessGrantModel(person_rid="ri.person.lina", asset_rid="ri.asset.vault", active=True))
        else:
            grant.active = True
        db.commit()

    pending = client.post(
        "/actions/asset.revoke_access/invoke",
        json={
            "input": {
                "person_rid": "ri.person.lina",
                "asset_rid": "ri.asset.vault",
                "reason": "execution status test",
            }
        },
        headers=BOB,
    ).json()
    applied = client.post(f"/approvals/{pending['approval_id']}/approve", headers=BOB).json()
    with SessionLocal() as db:
        run_iam_writeback_once(db)
        db.commit()

    status = client.get(f"/actions/executions/{applied['audit_id']}", headers=BOB).json()

    assert status["audit_id"] == applied["audit_id"]
    assert status["action_key"] == "asset.revoke_access"
    assert status["status"] == "applied"
    assert status["approval"]["id"] == pending["approval_id"]
    assert status["approval"]["status"] == "approved"
    assert status["simulation"]["count"] == 1
    assert status["writebacks"][0]["adapter"] == "iam"
    assert status["writebacks"][0]["status"] == "verified"
    assert status["writebacks"][0]["target"] == {"person_rid": "ri.person.lina", "asset_rid": "ri.asset.vault"}
