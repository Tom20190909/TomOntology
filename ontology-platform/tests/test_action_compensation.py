from __future__ import annotations

from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLogModel
from tests.test_smoke import BOB, client


def test_dry_run_does_not_record_compensation_plan() -> None:
    response = client.post(
        "/actions/access.request_review/invoke",
        json={
            "input": {"person_rid": "ri.person.zhangwei", "reason": "dry-run compensation should not persist"},
            "dry_run": True,
        },
        headers=BOB,
    ).json()

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, response["audit_id"])

    assert response["status"] == "simulated"
    assert audit is not None
    assert audit.status == "simulated"
    assert "compensation" not in audit.decision


def test_applied_action_audit_records_inverse_edit_compensation_plan() -> None:
    response = client.post(
        "/actions/access.request_review/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "reason": "compensation plan test"}},
        headers=BOB,
    ).json()
    created_rid = response["edits"][0]["rid"]

    with SessionLocal() as db:
        audit = (
            db.execute(
                select(AuditLogModel).where(AuditLogModel.id == response["audit_id"]).order_by(AuditLogModel.id.desc())
            )
            .scalars()
            .one()
        )

    assert response["status"] == "applied"
    assert audit.decision["function"] == {"key": "access.request_review", "version": "v1"}
    assert audit.decision["compensation"] == {
        "available": True,
        "edits": [
            {"op": "unlink", "from_rid": created_rid, "link_type": "aboutPerson", "to_rid": "ri.person.zhangwei"},
            {"op": "delete", "target_rid": created_rid},
        ],
        "unsupported_ops": [],
    }
