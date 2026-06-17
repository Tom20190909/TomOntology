from __future__ import annotations

from sqlalchemy import select

from app.db import SessionLocal
from app.models import IamAccessGrantModel, WritebackAttemptModel
from app.writeback.iam import run_iam_writeback_once
from tests.test_smoke import BOB, client


def test_iam_writeback_revokes_approved_access_and_verifies_source_state() -> None:
    with SessionLocal() as db:
        db.add(IamAccessGrantModel(person_rid="ri.person.lina", asset_rid="ri.asset.crm", active=True))
        db.commit()

    pending = client.post(
        "/actions/asset.revoke_access/invoke",
        json={
            "input": {
                "person_rid": "ri.person.lina",
                "asset_rid": "ri.asset.crm",
                "reason": "iam writeback revoke test",
            }
        },
        headers=BOB,
    ).json()
    applied = client.post(f"/approvals/{pending['approval_id']}/approve", headers=BOB).json()

    with SessionLocal() as db:
        result = run_iam_writeback_once(db)
        grant = db.get(IamAccessGrantModel, ("ri.person.lina", "ri.asset.crm"))
        attempt = (
            db.execute(select(WritebackAttemptModel).order_by(WritebackAttemptModel.id.desc()).limit(1)).scalars().one()
        )
        second = run_iam_writeback_once(db)
        db.commit()

    assert applied["status"] == "applied"
    assert result.processed >= 1
    assert grant is not None
    assert grant.active is False
    assert attempt.adapter == "iam"
    assert attempt.action_key == "asset.revoke_access"
    assert attempt.status == "verified"
    assert attempt.target == {"person_rid": "ri.person.lina", "asset_rid": "ri.asset.crm"}
    assert second.processed == 0
