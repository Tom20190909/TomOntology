from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.ingest.jdbc_connector import build_jdbc_pull_contract
from app.main import app
from app.models import EditLogModel, OutboxModel, RawBatchModel, RawRowModel, SourceRegistryModel
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
ALICE = {"X-Actor-Id": "alice"}
BOB = {"X-Actor-Id": "bob"}


VALID_JDBC_CONFIG = {
    "driver": "postgresql",
    "dsn": "jdbc:postgresql://warehouse.example.test/access",
    "query": "select employee_id, email from hr_employees",
    "auth_ref": "vault://jdbc/hr-readonly",
    "row_identity": "employee_id",
}


def test_jdbc_source_contract_allows_secret_refs_without_driver_runtime() -> None:
    source_key = "hr.jdbc.employees"
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "jdbc",
            "display_name": "HR JDBC Employees",
            "config": VALID_JDBC_CONFIG,
        },
        headers=BOB,
    )
    assert created.status_code == 201

    with SessionLocal() as db:
        source = db.get(SourceRegistryModel, source_key)
        assert source is not None
        assert source.config == VALID_JDBC_CONFIG
        outbox_count_before_pull = len(db.execute(select(OutboxModel.id)).all())
        edit_count_before_pull = len(db.execute(select(EditLogModel.id)).all())
        raw_row_count_before_pull = len(db.execute(select(RawRowModel.id)).all())

    contract = build_jdbc_pull_contract(source.config)
    assert contract.driver == "postgresql"
    assert contract.auth_ref == "vault://jdbc/hr-readonly"
    assert "password" not in contract.model_dump()

    response = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert response.status_code == 501
    with SessionLocal() as db:
        assert db.execute(select(RawBatchModel).where(RawBatchModel.source_key == source_key)).first() is None
        assert len(db.execute(select(RawRowModel.id)).all()) == raw_row_count_before_pull
        assert len(db.execute(select(EditLogModel.id)).all()) == edit_count_before_pull
        assert len(db.execute(select(OutboxModel.id)).all()) == outbox_count_before_pull


def test_jdbc_source_contract_rejects_missing_secret_ref() -> None:
    invalid_configs = [
        {
            "driver": "postgresql",
            "dsn": "jdbc:postgresql://warehouse.example.test/access",
            "query": "select employee_id from hr_employees",
            "row_identity": "employee_id",
        },
        {
            "driver": "postgresql",
            "dsn": "jdbc:postgresql://user:pass@warehouse.example.test/access",
            "query": "select employee_id from hr_employees",
            "auth_ref": "vault://jdbc/hr-readonly",
            "row_identity": "employee_id",
        },
        {
            "driver": "postgresql",
            "dsn": "jdbc:postgresql://warehouse.example.test/access?password=plain",
            "query": "select employee_id from hr_employees",
            "auth_ref": "vault://jdbc/hr-readonly",
            "row_identity": "employee_id",
        },
        {
            "driver": "postgresql",
            "dsn": "jdbc:postgresql://warehouse.example.test/access;user=hr;password=plain",
            "query": "select employee_id from hr_employees",
            "auth_ref": "vault://jdbc/hr-readonly",
            "row_identity": "employee_id",
        },
        dict(VALID_JDBC_CONFIG, driver_jar="file:///tmp/postgresql.jar"),
    ]
    for index, config in enumerate(invalid_configs):
        payload = {
            "key": f"hr.jdbc.invalid.{index}",
            "kind": "jdbc",
            "display_name": "Invalid JDBC",
            "config": config,
        }

        response = client.post("/sources", json=payload, headers=BOB)

        assert response.status_code == 422


def test_jdbc_pull_denies_non_admin_before_source_lookup() -> None:
    assert client.post("/sources/missing.jdbc.for.alice/pull", headers=ALICE).status_code == 403
