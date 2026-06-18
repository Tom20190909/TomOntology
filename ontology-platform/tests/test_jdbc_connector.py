from __future__ import annotations

import json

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


class _FakeJdbcResult:
    def mappings(self):
        return self

    def all(self) -> list[dict[str, str]]:
        return [
            {"employee_id": "E-JDBC-1", "email": "jdbc.one@example.test"},
            {"employee_id": "E-JDBC-2", "email": "jdbc.two@example.test"},
        ]


class _FakeJdbcConnection:
    statement: str = ""
    statements: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def execute(self, statement):
        self.statement = str(statement)
        self.statements.append(self.statement)
        if self.statement == "SET TRANSACTION READ ONLY":
            return _FakeJdbcResult()
        return _FakeJdbcResult()


class _FakeJdbcEngine:
    connection = _FakeJdbcConnection()

    def connect(self) -> _FakeJdbcConnection:
        return self.connection


def test_jdbc_source_pulls_rows_to_raw_landing_with_secret_ref(monkeypatch) -> None:
    source_key = "hr.jdbc.runtime"
    created_urls = []

    def fake_create_engine(url):
        created_urls.append(url)
        return _FakeJdbcEngine()

    monkeypatch.setattr("app.ingest.jdbc_connector.create_engine", fake_create_engine)
    monkeypatch.setenv(
        "JDBC_AUTH_SECRETS_JSON",
        json.dumps({"vault://jdbc/hr-readonly": {"username": "hr_reader", "password": "secret-password"}}),
    )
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

    contract = build_jdbc_pull_contract(source.config)
    assert contract.driver == "postgresql"
    assert contract.auth_ref == "vault://jdbc/hr-readonly"
    assert "password" not in contract.model_dump()

    response = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert response.status_code == 201
    body = response.json()
    assert body["source_key"] == source_key
    assert body["row_count"] == 2
    assert body["provenance"]["connector"] == "jdbc"
    assert body["provenance"]["dsn_host"] == "warehouse.example.test"
    assert body["provenance"]["row_identity"] == "employee_id"
    assert "secret-password" not in str(body)
    assert created_urls
    assert "secret-password" not in str(created_urls[0])
    assert "SET TRANSACTION READ ONLY" in _FakeJdbcEngine.connection.statements
    assert VALID_JDBC_CONFIG["query"] in _FakeJdbcEngine.connection.statements
    with SessionLocal() as db:
        batch = db.execute(select(RawBatchModel).where(RawBatchModel.source_key == source_key)).scalars().one()
        rows = (
            db.execute(select(RawRowModel).where(RawRowModel.batch_key == batch.key).order_by(RawRowModel.ordinal))
            .scalars()
            .all()
        )
        assert [row.data["employee_id"] for row in rows] == ["E-JDBC-1", "E-JDBC-2"]
        assert db.execute(select(EditLogModel).where(EditLogModel.action_key == "source.land_raw_batch")).first()
        assert db.execute(select(OutboxModel).where(OutboxModel.topic == "ontology.edits.applied")).first()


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
        dict(VALID_JDBC_CONFIG, query="delete from hr_employees"),
        dict(VALID_JDBC_CONFIG, query="select employee_id from hr_employees; drop table hr_employees"),
        dict(VALID_JDBC_CONFIG, query="select employee_id into temp leaked from hr_employees"),
        dict(VALID_JDBC_CONFIG, query="select nextval('employee_seq')"),
        dict(VALID_JDBC_CONFIG, query="select pg_advisory_lock(1)"),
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


def test_jdbc_pull_without_secret_resolver_does_not_land_rows(monkeypatch) -> None:
    monkeypatch.delenv("JDBC_AUTH_SECRETS_JSON", raising=False)
    source_key = "hr.jdbc.noresolver"
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "jdbc",
            "display_name": "HR JDBC No Resolver",
            "config": VALID_JDBC_CONFIG,
        },
        headers=BOB,
    )
    assert created.status_code == 201
    with SessionLocal() as db:
        outbox_count_before_pull = len(db.execute(select(OutboxModel.id)).all())
        edit_count_before_pull = len(db.execute(select(EditLogModel.id)).all())
        raw_row_count_before_pull = len(db.execute(select(RawRowModel.id)).all())

    response = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert response.status_code == 501
    with SessionLocal() as db:
        assert db.execute(select(RawBatchModel).where(RawBatchModel.source_key == source_key)).first() is None
        assert len(db.execute(select(RawRowModel.id)).all()) == raw_row_count_before_pull
        assert len(db.execute(select(EditLogModel.id)).all()) == edit_count_before_pull
        assert len(db.execute(select(OutboxModel.id)).all()) == outbox_count_before_pull


def test_jdbc_env_json_secret_resolver_is_disabled_in_production(monkeypatch) -> None:
    source_key = "hr.jdbc.production.noenv"

    def fail_if_engine_is_opened(_url):
        raise AssertionError("production must fail before opening a JDBC connection with env JSON secrets")

    monkeypatch.setattr("app.ingest.jdbc_connector.create_engine", fail_if_engine_is_opened)
    monkeypatch.setattr("app.ingest.jdbc_connector.settings.app_env", "production")
    monkeypatch.setenv(
        "JDBC_AUTH_SECRETS_JSON",
        json.dumps({"vault://jdbc/hr-readonly": {"username": "hr_reader", "password": "secret-password"}}),
    )
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "jdbc",
            "display_name": "HR JDBC Production No Env",
            "config": VALID_JDBC_CONFIG,
        },
        headers=BOB,
    )
    assert created.status_code == 201
    with SessionLocal() as db:
        outbox_count_before_pull = len(db.execute(select(OutboxModel.id)).all())
        edit_count_before_pull = len(db.execute(select(EditLogModel.id)).all())
        raw_row_count_before_pull = len(db.execute(select(RawRowModel.id)).all())

    response = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert response.status_code == 501
    assert response.json()["detail"] == "production jdbc secret resolver is not configured"
    with SessionLocal() as db:
        assert db.execute(select(RawBatchModel).where(RawBatchModel.source_key == source_key)).first() is None
        assert len(db.execute(select(RawRowModel.id)).all()) == raw_row_count_before_pull
        assert len(db.execute(select(EditLogModel.id)).all()) == edit_count_before_pull
        assert len(db.execute(select(OutboxModel.id)).all()) == outbox_count_before_pull
