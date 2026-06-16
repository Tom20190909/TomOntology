from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, init_db
from app.main import app
from app.models import ObjectModel, OutboxModel, RawBatchModel, RawRowModel
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
ALICE = {"X-Actor-Id": "alice"}
BOB = {"X-Actor-Id": "bob"}


def test_admin_can_pull_registered_csv_source_to_raw_landing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "csv_landing_root", str(tmp_path))
    csv_path = tmp_path / "employees.csv"
    csv_path.write_text("employee_id,email\nE-1,one@example.test\nE-2,two@example.test\n", encoding="utf-8")
    source_key = "hr.csv.employees"
    registered = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "csv",
            "display_name": "HR CSV Employees",
            "config": {"path": "employees.csv"},
        },
        headers=BOB,
    )
    assert registered.status_code == 201
    with SessionLocal() as db:
        object_count_before = len(db.execute(select(ObjectModel.rid)).all())

    pulled = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert pulled.status_code == 201
    body = pulled.json()
    assert body["source_key"] == source_key
    assert body["row_count"] == 2
    assert body["status"] == "landed"
    assert body["provenance"]["connector"] == "csv"
    assert body["provenance"]["path"] == "employees.csv"
    assert body["key"].startswith(f"{source_key}:")

    with SessionLocal() as db:
        object_count_after = len(db.execute(select(ObjectModel.rid)).all())
        rows = db.execute(select(RawRowModel).where(RawRowModel.batch_key == body["key"])).scalars().all()
        outbox_count_after_pull = len(db.execute(select(OutboxModel.id)).all())
        raw_row_count_after_pull = len(db.execute(select(RawRowModel.id)).all())

    assert object_count_after == object_count_before
    assert [row.data for row in rows] == [
        {"employee_id": "E-1", "email": "one@example.test"},
        {"employee_id": "E-2", "email": "two@example.test"},
    ]

    repeated = client.post(f"/sources/{source_key}/pull", headers=BOB)
    assert repeated.status_code == 200
    assert repeated.json()["key"] == body["key"]
    with SessionLocal() as db:
        assert len(db.execute(select(RawBatchModel).where(RawBatchModel.source_key == source_key)).scalars().all()) == 1
        assert len(db.execute(select(RawRowModel.id)).all()) == raw_row_count_after_pull
        assert len(db.execute(select(OutboxModel.id)).all()) == outbox_count_after_pull


def test_csv_pull_requires_admin_csv_kind_and_existing_file(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "csv_landing_root", str(tmp_path))
    csv_path = tmp_path / "assets.csv"
    csv_path.write_text("asset_id,name\nA-1,CRM\n", encoding="utf-8")
    csv_source = "asset.csv.inventory"
    assert (
        client.post(
            "/sources",
            json={
                "key": csv_source,
                "kind": "csv",
                "display_name": "Asset CSV",
                "config": {"path": "assets.csv"},
            },
            headers=BOB,
        ).status_code
        == 201
    )

    assert client.post(f"/sources/{csv_source}/pull", headers=ALICE).status_code == 403
    assert client.post("/sources/missing.csv.for.alice/pull", headers=ALICE).status_code == 403

    jdbc_source = "asset.jdbc.inventory"
    assert (
        client.post(
            "/sources",
            json={
                "key": jdbc_source,
                "kind": "jdbc",
                "display_name": "Asset JDBC",
                "config": {
                    "driver": "postgresql",
                    "dsn": "jdbc:postgresql://inventory.example.test/assets",
                    "query": "select asset_id, name from assets",
                    "auth_ref": "vault://jdbc/assets",
                    "row_identity": "asset_id",
                },
            },
            headers=BOB,
        ).status_code
        == 201
    )
    assert client.post(f"/sources/{jdbc_source}/pull", headers=ALICE).status_code == 403
    assert client.post(f"/sources/{jdbc_source}/pull", headers=BOB).status_code == 501

    missing_source = "asset.csv.missing"
    assert (
        client.post(
            "/sources",
            json={
                "key": missing_source,
                "kind": "csv",
                "display_name": "Missing CSV",
                "config": {"path": "missing.csv"},
            },
            headers=BOB,
        ).status_code
        == 201
    )
    assert client.post(f"/sources/{missing_source}/pull", headers=BOB).status_code == 404


def test_csv_pull_keeps_generated_batch_key_within_schema_limit(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "csv_landing_root", str(tmp_path))
    csv_path = tmp_path / "long-key.csv"
    csv_path.write_text("id,value\n1,ok\n", encoding="utf-8")
    source_key = "c" * 128
    assert (
        client.post(
            "/sources",
            json={
                "key": source_key,
                "kind": "csv",
                "display_name": "Long CSV Source",
                "config": {"path": "long-key.csv"},
            },
            headers=BOB,
        ).status_code
        == 201
    )

    response = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert response.status_code == 201
    assert len(response.json()["key"]) <= 128


def test_csv_pull_rejects_files_outside_allowed_root(tmp_path: Path, monkeypatch) -> None:
    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    monkeypatch.setattr(settings, "csv_landing_root", str(allowed_root))
    outside = tmp_path / "outside.csv"
    outside.write_text("id,value\n1,nope\n", encoding="utf-8")
    source_key = "hr.csv.outside"
    assert (
        client.post(
            "/sources",
            json={
                "key": source_key,
                "kind": "csv",
                "display_name": "Outside CSV",
                "config": {"path": "../outside.csv"},
            },
            headers=BOB,
        ).status_code
        == 201
    )

    response = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert response.status_code == 403
