from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import routes
from app.db import SessionLocal, init_db
from app.main import app
from app.models import AuditLogModel, EditLogModel, OutboxModel, SourceRegistryModel
from app.schemas import ActionResult
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
ALICE = {"X-Actor-Id": "alice"}
BOB = {"X-Actor-Id": "bob"}


def test_admin_can_register_and_list_source_metadata() -> None:
    payload = {
        "key": "hr.employee",
        "kind": "csv",
        "display_name": "HR Employees",
        "config": {
            "path": "s3://enterprise-access-risk/hr/employees.csv",
            "auth_ref": "vault://hr/readonly",
        },
        "classification": "confidential",
    }

    created = client.post("/sources", json=payload, headers=BOB)

    assert created.status_code == 201
    body = created.json()
    assert body["key"] == "hr.employee"
    assert body["kind"] == "csv"
    assert body["display_name"] == "HR Employees"
    assert body["classification"] == "confidential"
    assert body["config"] == payload["config"]

    listed = client.get("/sources", headers=BOB)
    assert listed.status_code == 200
    assert any(source["key"] == "hr.employee" for source in listed.json())

    with SessionLocal() as db:
        edit = db.execute(
            select(EditLogModel).where(EditLogModel.target_rid == "hr.employee").order_by(EditLogModel.id.desc())
        ).scalar_one()
        audit = db.execute(
            select(AuditLogModel)
            .where(AuditLogModel.action_key == "source.register")
            .order_by(AuditLogModel.id.desc())
            .limit(1)
        ).scalar_one()
        outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalar_one()

    assert edit.op == "register_source"
    assert edit.action_key == "source.register"
    assert len(edit.idempotency_key or "") <= 128
    assert audit.status == "applied"
    assert audit.edits == [edit.payload]
    assert outbox.payload["action_key"] == "source.register"
    assert outbox.payload["edits"] == [edit.payload]


def test_source_register_action_can_be_invoked_directly() -> None:
    payload = {
        "input": {
            "key": "asset.cmdb",
            "kind": "rest",
            "display_name": "Asset CMDB",
            "config": {"endpoint": "https://inventory.example.test/assets", "auth_ref": "vault://asset/cmdb"},
            "classification": "internal",
        }
    }

    response = client.post("/actions/source.register/invoke", json=payload, headers=BOB)

    assert response.status_code == 200
    assert response.json()["status"] == "applied"
    with SessionLocal() as db:
        source = db.get(SourceRegistryModel, "asset.cmdb")
    assert source is not None


def test_non_admin_cannot_register_or_list_sources() -> None:
    payload = {
        "key": "asset.inventory",
        "kind": "rest",
        "display_name": "Asset Inventory",
        "config": {"endpoint": "https://inventory.example.test/assets", "auth_ref": "vault://asset/reader"},
    }

    assert client.post("/sources", json=payload, headers=ALICE).status_code == 403
    assert client.get("/sources", headers=ALICE).status_code == 403

    existing_payload = {
        "key": "hr.employee",
        "kind": "csv",
        "display_name": "Existing Probe",
        "config": {"path": "employees.csv"},
    }
    assert client.post("/sources", json=existing_payload, headers=ALICE).status_code == 403


def test_source_registry_api_delegates_to_action_runtime(monkeypatch) -> None:
    calls = []

    def fake_invoke(db, action, actor, req):
        calls.append((action.key, actor.id, req.input))
        db.add(
            SourceRegistryModel(
                key=req.input["key"],
                kind=req.input["kind"],
                display_name=req.input["display_name"],
                config=req.input["config"],
                classification=req.input["classification"],
                created_by=actor.id,
            )
        )
        db.commit()
        return ActionResult(status="applied", edits=[{"op": "register_source", "source_key": req.input["key"]}])

    monkeypatch.setattr(routes.action_runtime, "invoke", fake_invoke)
    payload = {
        "key": "hr.contractors",
        "kind": "csv",
        "display_name": "HR Contractors",
        "config": {"path": "s3://enterprise-access-risk/hr/contractors.csv", "auth_ref": "vault://hr/readonly"},
    }

    response = client.post("/sources", json=payload, headers=BOB)

    assert response.status_code == 201
    assert calls == [
        (
            "source.register",
            "bob",
            {
                "key": "hr.contractors",
                "kind": "csv",
                "display_name": "HR Contractors",
                "config": payload["config"],
                "classification": "internal",
            },
        )
    ]


def test_source_registry_rejects_inline_secrets() -> None:
    forbidden_configs = [
        {"dsn": "jdbc:postgresql://iam/audit", "password": "plain-text-secret"},
        {"headers": {"Authorization": "Bearer plain-text-token"}},
        {"dsn": "postgresql://user:plain-text-password@db.example.test/iam"},
        {"apiKey": "plain-text-key"},
        {"auth_ref": "plain-text-token"},
        {"password_ref": "plain-text-password"},
        {"secret_ref": "s3cr3t"},
    ]
    for index, config in enumerate(forbidden_configs):
        payload = {
            "key": f"iam.audit.{index}",
            "kind": "jdbc",
            "display_name": "IAM Audit",
            "config": config,
        }

        response = client.post("/sources", json=payload, headers=BOB)

        assert response.status_code == 422


def test_source_registry_max_length_key_keeps_edit_idempotency_bounded() -> None:
    key = "s" * 128
    payload = {
        "key": key,
        "kind": "csv",
        "display_name": "Long Key Source",
        "config": {"path": "s3://enterprise-access-risk/long-key.csv", "auth_ref": "vault://long-key/reader"},
    }

    response = client.post("/sources", json=payload, headers=BOB)

    assert response.status_code == 201
    with SessionLocal() as db:
        edit = db.execute(select(EditLogModel).where(EditLogModel.target_rid == key)).scalar_one()
    assert edit.idempotency_key is not None
    assert len(edit.idempotency_key) <= 128
