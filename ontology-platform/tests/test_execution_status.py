from __future__ import annotations

from app.db import SessionLocal
from app.models import IamAccessGrantModel
from app.writeback.iam import run_iam_writeback_once
from tests.test_smoke import BOB, client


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
