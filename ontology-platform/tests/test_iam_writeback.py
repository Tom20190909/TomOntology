from __future__ import annotations

from sqlalchemy import select

from app.db import SessionLocal
from app.models import IamAccessGrantModel, LinkModel, WritebackAttemptModel
from app.writeback.iam import reconcile_iam_writeback, run_iam_writeback_once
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
        reconciled = reconcile_iam_writeback(db)
        db.refresh(attempt)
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
    assert reconciled.drift == 0
    assert attempt.result["reconciled"] is True
    assert second.processed == 0


def test_failed_iam_writeback_records_compensation_inputs() -> None:
    with SessionLocal() as db:
        grant = db.get(IamAccessGrantModel, ("ri.person.lina", "ri.asset.crm"))
        if grant is not None:
            db.delete(grant)
        existing_link = (
            db.execute(
                select(LinkModel)
                .where(
                    LinkModel.from_rid == "ri.person.lina",
                    LinkModel.link_type == "accessedAsset",
                    LinkModel.to_rid == "ri.asset.crm",
                )
                .limit(1)
            )
            .scalars()
            .first()
        )
        if existing_link is None:
            db.add(LinkModel(from_rid="ri.person.lina", link_type="accessedAsset", to_rid="ri.asset.crm"))
        db.commit()

    pending = client.post(
        "/actions/asset.revoke_access/invoke",
        json={
            "input": {
                "person_rid": "ri.person.lina",
                "asset_rid": "ri.asset.crm",
                "reason": "iam writeback failure compensation test",
            }
        },
        headers=BOB,
    ).json()
    applied = client.post(f"/approvals/{pending['approval_id']}/approve", headers=BOB).json()

    with SessionLocal() as db:
        run_iam_writeback_once(db)
        attempt = (
            db.execute(select(WritebackAttemptModel).order_by(WritebackAttemptModel.id.desc()).limit(1)).scalars().one()
        )
        db.commit()

    assert applied["status"] == "applied"
    assert attempt.status == "failed"
    assert attempt.result["error"] == "iam access grant not found"
    assert attempt.result["compensation"]["available"] is True
    assert attempt.result["compensation"]["edits"] == [
        {
            "op": "link",
            "from_rid": "ri.person.lina",
            "link_type": "accessedAsset",
            "to_rid": "ri.asset.crm",
        }
    ]
