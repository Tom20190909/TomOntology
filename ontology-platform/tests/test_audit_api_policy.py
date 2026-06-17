from __future__ import annotations

from app.core import edit_engine
from app.core import edits as E
from app.core.audit import write_audit
from app.db import SessionLocal
from tests.test_smoke import ALICE, BOB, client


def _write_confidential_edit() -> None:
    with SessionLocal() as db:
        edit_engine.apply(
            db,
            [E.modify("ri.asset.crm", "owner", "sales")],
            actor="bob",
            action_key="test.confidential_audit",
            idempotency_key=None,
        )
        write_audit(
            db,
            actor="bob",
            action_key="test.confidential_audit",
            purpose=None,
            decision={"target_rids": ["ri.asset.crm"]},
            edits=[{"op": "modify", "target_rid": "ri.asset.crm"}],
            simulation={"changes": [{"op": "modify", "rid": "ri.asset.crm"}]},
            status="simulated",
        )
        db.commit()


def test_audit_and_edit_logs_are_not_globally_readable() -> None:
    _write_confidential_edit()

    assert client.get("/audit", headers=ALICE).status_code == 403
    assert client.get("/edits", headers=ALICE).status_code == 403

    audit = client.get("/audit", headers=BOB)
    edits = client.get("/edits", headers=BOB)

    assert audit.status_code == 200
    assert edits.status_code == 200
    assert any(row["action"] == "test.confidential_audit" for row in audit.json())
    assert any(row["action"] == "test.confidential_audit" for row in edits.json())
